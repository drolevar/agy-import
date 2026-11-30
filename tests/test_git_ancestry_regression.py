import os, re, subprocess, tempfile, unittest
from pathlib import Path

class GitAncestryRegression(unittest.TestCase):
    def xrun(self,args,cwd,check=True):
        cp=subprocess.run(args,cwd=cwd,capture_output=True,text=True)
        if check and cp.returncode: self.fail(f"{' '.join(args)} failed\nstdout={cp.stdout}\nstderr={cp.stderr}")
        return cp

    def test_actual_automerge_fetch_sequence_preserves_merge_base(self):
        repo_root=Path(__file__).parents[1]
        workflow=(repo_root/'.github/workflows/maintenance-automerge.yml').read_text()
        fetch_lines=[line.strip() for line in workflow.splitlines() if line.strip().startswith('git fetch') and 'origin' in line]
        self.assertTrue(fetch_lines,'workflow does not fetch PR ancestry')
        self.assertFalse(any('--depth' in line for line in fetch_lines),f'PR ancestry fetch must not be shallow: {fetch_lines}')
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); bare=root/'origin.git'; seed=root/'seed'
            self.xrun(['git','init','--bare',str(bare)],root)
            self.xrun(['git','clone',str(bare),str(seed)],root)
            policy=(repo_root/'.github/maintenance/validate_pr_policy.py').read_text()
            (seed/'.github/maintenance').mkdir(parents=True)
            (seed/'.github/maintenance/validate_pr_policy.py').write_text(policy)
            (seed/'release').mkdir(); (seed/'release/intent.json').write_text('{"helper_version":"0.1.0","publish":false}\n')
            self.xrun(['git','add','.'],seed); self.xrun(['git','-c','user.name=t','-c','user.email=t@e','commit','-m','base'],seed)
            base=self.xrun(['git','rev-parse','HEAD'],seed).stdout.strip()
            self.xrun(['git','push','origin','HEAD:main'],seed)
            self.xrun(['git','checkout','-b','maintenance/agy-test'],seed)
            (seed/'release/intent.json').write_text('{"helper_version":"0.1.1","publish":false}\n')
            self.xrun(['git','add','.'],seed); self.xrun(['git','-c','user.name=t','-c','user.email=t@e','commit','-m','maintenance'],seed)
            head=self.xrun(['git','rev-parse','HEAD'],seed).stdout.strip()
            self.xrun(['git','push','origin','maintenance/agy-test'],seed)

            controller=root/'controller'
            self.xrun(['git','clone',str(bare),str(controller)],root)
            self.xrun(['git','checkout','main'],controller)
            # Mirror the workflow: trusted policy comes from main, then the PR branch is fetched for diffing.
            trusted=(controller/'trusted-policy.py')
            self.xrun(['git','show','origin/main:.github/maintenance/validate_pr_policy.py'],controller)
            trusted.write_text(self.xrun(['git','show','origin/main:.github/maintenance/validate_pr_policy.py'],controller).stdout)
            self.xrun(['git','fetch','origin','+refs/heads/maintenance/agy-test:refs/remotes/maintenance/7'],controller)
            cp=self.xrun(['python3',str(trusted),base,head],controller,check=False)
            self.assertEqual(cp.returncode,0,cp.stdout+cp.stderr)
            self.assertIn('path policy passed',cp.stdout)

if __name__=='__main__': unittest.main()
