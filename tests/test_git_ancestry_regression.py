"""Real-Git ancestry coverage for the trusted heartbeat's PR inspection."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT=Path(__file__).parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import maintenance_pipeline as pipeline


class GitAncestryRegression(unittest.TestCase):
    def xrun(self,args,cwd,check=True):
        cp=subprocess.run(args,cwd=cwd,capture_output=True,text=True)
        if check and cp.returncode:
            self.fail(f"{' '.join(args)} failed\nstdout={cp.stdout}\nstderr={cp.stderr}")
        return cp

    def commit(self,cwd,message):
        self.xrun(['git','add','.'],cwd)
        self.xrun(['git','-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m',message],cwd)
        return self.xrun(['git','rev-parse','HEAD'],cwd).stdout.strip()

    def fixture(self,root):
        bare=root/'origin.git'; seed=root/'seed'
        self.xrun(['git','init','--bare',str(bare)],root)
        self.xrun(['git','clone',str(bare),str(seed)],root)
        self.xrun(['git','checkout','-b','main'],seed)
        (seed/'.github/maintenance').mkdir(parents=True)
        (seed/'.github/maintenance/validate_pr_policy.py').write_text(
            (ROOT/'.github/maintenance/validate_pr_policy.py').read_text())
        (seed/'release').mkdir()
        (seed/'compatibility').mkdir()
        (seed/'release/intent.json').write_text(json.dumps({
            'schema_version':1,'helper_version':'0.1.1','publish':True,
            'supported_agy_builds':['1.5.20'],'notes':'docs/release-notes/v0.1.1.md'}))
        existing={'release_tag':'1.5.20','version':'1.5.20','archive_sha256':'a'*64,
            'effective_binary_sha256':'b'*64,'os':'linux','arch':'amd64','status':'certified'}
        (seed/'compatibility/certified-builds.json').write_text(json.dumps({'schema_version':1,'builds':[existing]}))
        ancestor=self.commit(seed,'trusted common ancestor')
        self.xrun(['git','push','origin','main'],seed)

        self.xrun(['git','checkout','-b','maintenance/agy-test'],seed)
        candidate={'release_tag':'1.5.21','version':'1.5.21','archive_sha256':'c'*64,
            'effective_binary_sha256':'d'*64,'os':'linux','arch':'amd64','status':'certified'}
        (seed/'release/intent.json').write_text(json.dumps({
            'schema_version':1,'helper_version':'0.1.2','publish':True,
            'supported_agy_builds':['1.5.20','1.5.21'],'notes':'docs/release-notes/v0.1.2.md'}))
        (seed/'compatibility/certified-builds.json').write_text(json.dumps({'schema_version':1,'builds':[existing,candidate]}))
        head=self.commit(seed,'exact-build maintenance update')
        # GitHub's pull-ref remains available even when an ordinary source branch
        # is absent. The controller must fetch this exact ref with its ancestry.
        self.xrun(['git','push','origin','HEAD:refs/pull/7/head'],seed)

        self.xrun(['git','checkout','main'],seed)
        (seed/'docs').mkdir()
        for index in range(3):
            (seed/'docs/base-progress.txt').write_text(f'trusted base advance {index}\n')
            main=self.commit(seed,'advance trusted main '+str(index))
        self.xrun(['git','push','origin','main'],seed)

        controller=root/'controller'
        self.xrun(['git','clone','--single-branch','--branch','main',bare.as_uri(),str(controller)],root)
        return seed,controller,ancestor,main,head

    def test_actual_heartbeat_snapshot_fetch_preserves_real_merge_base(self):
        with tempfile.TemporaryDirectory() as td:
            seed,controller,ancestor,main,head=self.fixture(Path(td))
            commands=[]; real_git=pipeline.git
            def record(*args,check=True):
                commands.append(args)
                return real_git(*args,check=check)
            with contextlib.chdir(controller),mock.patch.object(pipeline,'git',side_effect=record):
                snapshot=pipeline.git_snapshot(7,head)
            self.assertEqual(snapshot['head'],head)
            self.assertEqual(snapshot['main'],main)
            self.assertTrue(snapshot['behind'])
            self.assertIn('docs/base-progress.txt',snapshot['protected_base_differences'])
            self.assertEqual(snapshot['intent']['helper_version'],'0.1.2')
            self.assertEqual(snapshot['main_intent']['helper_version'],'0.1.1')
            self.assertEqual(len(snapshot['builds']),2)
            self.assertEqual(len(snapshot['main_builds']),1)
            fetch=[args for args in commands if args[0]=='fetch']
            self.assertEqual(len(fetch),1)
            self.assertIn('+refs/pull/7/head:refs/remotes/maintenance/7',fetch[0])
            self.assertFalse(any(arg.startswith('--depth') for arg in fetch[0]))
            self.assertFalse(any(args[0] in {'checkout','switch'} for args in commands))
            actual=self.xrun(['git','merge-base',main,head],controller).stdout.strip()
            self.assertEqual(actual,ancestor)
            self.assertEqual(self.xrun(['git','rev-parse','--is-shallow-repository'],controller).stdout.strip(),'false')
            self.assertEqual(self.xrun(['git','rev-parse','HEAD'],controller).stdout.strip(),main)
            policy=Path(td)/'trusted-policy.py'
            policy.write_text(self.xrun(['git','show',main+':.github/maintenance/validate_pr_policy.py'],controller).stdout)
            result=self.xrun([sys.executable,str(policy),main,head],controller,check=False)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('path policy passed',result.stdout)

    def test_fetched_different_head_stops_before_pr_metadata_or_code(self):
        with tempfile.TemporaryDirectory() as td:
            _,controller,_,main,head=self.fixture(Path(td))
            with contextlib.chdir(controller):
                self.assertEqual(pipeline.git_snapshot(7,'f'*40),{'head_changed':True})
            self.assertEqual(self.xrun(['git','rev-parse','HEAD'],controller).stdout.strip(),main)

    def test_protected_pr_change_fails_without_executing_pr_script(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            seed,controller,_,main,_=self.fixture(root)
            self.xrun(['git','checkout','maintenance/agy-test'],seed)
            marker=root/'untrusted-executed'
            (seed/'scripts').mkdir()
            (seed/'scripts/maintenance_pipeline.py').write_text(
                'from pathlib import Path\nPath('+repr(str(marker))+').write_text("executed")\n')
            changed=self.commit(seed,'untrusted controller change')
            self.xrun(['git','push','origin','HEAD:refs/pull/7/head'],seed)
            with contextlib.chdir(controller):
                with self.assertRaisesRegex(RuntimeError,'path policy'):
                    pipeline.git_snapshot(7,changed)
            self.assertFalse(marker.exists())
            self.assertEqual(self.xrun(['git','rev-parse','HEAD'],controller).stdout.strip(),main)


if __name__=='__main__': unittest.main()
