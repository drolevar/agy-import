import hashlib, json, tempfile, unittest
from pathlib import Path
from unittest import mock
import sys
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import publish_release

class PublishReleaseTest(unittest.TestCase):
    def make_assets(self):
        tmp=tempfile.TemporaryDirectory(); root=Path(tmp.name)
        asset=root/'agy-import_0.1.1_linux_amd64.tar.gz'; asset.write_bytes(b'asset')
        (root/'SHA256SUMS').write_text(hashlib.sha256(b'asset').hexdigest()+'  agy-import_0.1.1_linux_amd64.tar.gz\n')
        (root/'compatibility-manifest.json').write_text(json.dumps({'helper_version':'0.1.1','commit_sha':'c'*40,'certified_agy_builds':[]}))
        return tmp,root

    def args(self,root):
        return type('Args',(),{'repo':'drolevar/agy-import','tag':'helper/v0.1.1','commit':'c'*40,'assets_dir':str(root),'notes':'notes.md','title':'title','dry_run':False})()

    def test_conflicting_remote_tag_refuses(self):
        tmp,root=self.make_assets()
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='d'*40), mock.patch.object(publish_release,'is_ancestor',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'conflicting commit'):
                publish_release.publish(self.args(root))

    def test_published_ancestor_is_noop(self):
        tmp,root=self.make_assets()
        release={'isDraft':False,'assets':[]}
        def fake_run(cmd,check=True,mutation=False,dry_run=False):
            if 'download' in cmd:
                target=Path(cmd[cmd.index('--dir')+1])/'compatibility-manifest.json'
                target.write_text(json.dumps({'helper_version':'0.1.1','commit_sha':'a'*40,'certified_agy_builds':[]}))
            return type('CP',(),{'stdout':'','stderr':'','returncode':0})()
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='a'*40), mock.patch.object(publish_release,'is_ancestor',return_value=True), mock.patch.object(publish_release,'gh_json',return_value=release), mock.patch.object(publish_release,'run',side_effect=fake_run):
            self.assertEqual(publish_release.publish(self.args(root)),0)

    def test_draft_asset_conflict_refuses_overwrite(self):
        tmp,root=self.make_assets()
        release={'isDraft':True,'assets':[{'name':'agy-import_0.1.1_linux_amd64.tar.gz'}]}
        def fake_download(cmd,check=True,mutation=False,dry_run=False):
            if cmd[:2]==['gh','release'] and 'download' in cmd:
                target=Path(cmd[cmd.index('--dir')+1])/'agy-import_0.1.1_linux_amd64.tar.gz'; target.write_bytes(b'wrong')
            return type('CP',(),{'stdout':'','stderr':'','returncode':0})()
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='c'*40), mock.patch.object(publish_release,'gh_json',side_effect=[release,release]), mock.patch.object(publish_release,'run',side_effect=fake_download):
            with self.assertRaisesRegex(RuntimeError,'conflicts'):
                publish_release.publish(self.args(root))

    def test_disabled_publication_job_is_job_level(self):
        text=(Path(__file__).parents[1]/'.github/workflows/release.yml').read_text()
        self.assertIn("vars.AUTO_RELEASE_ENABLED == 'true'",text)
        publish_section=text.split('  publish:',1)[1]
        self.assertIn("if: github.repository == 'drolevar/agy-import' && needs.intent.outputs.publish == 'true' && vars.AUTO_RELEASE_ENABLED == 'true'",publish_section)
        self.assertNotIn('exit 0; fi\n        env:\n          AUTO_RELEASE_ENABLED',publish_section)

if __name__=='__main__': unittest.main()

class PublishDraftRecoveryTest(unittest.TestCase):
    def make_assets(self):
        tmp=tempfile.TemporaryDirectory(); root=Path(tmp.name)
        asset_bytes=b'asset-v1'; asset=root/'agy-import_0.1.1_linux_amd64.tar.gz'; asset.write_bytes(asset_bytes)
        (root/'SHA256SUMS').write_text(hashlib.sha256(asset_bytes).hexdigest()+'  agy-import_0.1.1_linux_amd64.tar.gz\n')
        (root/'compatibility-manifest.json').write_text(json.dumps({'helper_version':'0.1.1','commit_sha':'c'*40,'certified_agy_builds':[]}))
        return tmp,root,asset_bytes

    def args(self,root):
        return type('Args',(),{'repo':'drolevar/agy-import','tag':'helper/v0.1.1','commit':'c'*40,'assets_dir':str(root),'notes':'notes.md','title':'title','dry_run':False})()

    def test_draft_at_ancestor_refuses_newer_artifact_commit(self):
        tmp,root,_=self.make_assets(); release={'isDraft':True,'targetCommitish':'a'*40,'assets':[]}
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='a'*40), mock.patch.object(publish_release,'is_ancestor',return_value=True), mock.patch.object(publish_release,'gh_json',return_value=release):
            with self.assertRaisesRegex(RuntimeError,'draft'):
                publish_release.publish(self.args(root))

    def test_draft_without_materialized_tag_requires_exact_target(self):
        tmp,root,_=self.make_assets(); release={'isDraft':True,'targetCommitish':'a'*40,'assets':[]}
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value=None), mock.patch.object(publish_release,'gh_json',return_value=release):
            with self.assertRaisesRegex(RuntimeError,'target'):
                publish_release.publish(self.args(root))

    def test_same_commit_partial_upload_recovers_missing_assets_only(self):
        tmp,root,asset_bytes=self.make_assets()
        existing={'name':'agy-import_0.1.1_linux_amd64.tar.gz'}
        release={'isDraft':True,'targetCommitish':'c'*40,'assets':[existing]}
        refreshed={'assets':[{'name':'agy-import_0.1.1_linux_amd64.tar.gz'},{'name':'SHA256SUMS'},{'name':'compatibility-manifest.json'}]}
        uploads=[]
        def fake_run(cmd,check=True,mutation=False,dry_run=False):
            if 'download' in cmd:
                target=Path(cmd[cmd.index('--dir')+1])/'agy-import_0.1.1_linux_amd64.tar.gz'; target.write_bytes(asset_bytes)
            if 'upload' in cmd: uploads.append(cmd)
            return type('CP',(),{'stdout':'','stderr':'','returncode':0})()
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='c'*40), mock.patch.object(publish_release,'gh_json',side_effect=[release,refreshed]), mock.patch.object(publish_release,'run',side_effect=fake_run):
            self.assertEqual(publish_release.publish(self.args(root)),0)
        self.assertEqual(len(uploads),2)
        self.assertFalse(any('agy-import_0.1.1_linux_amd64.tar.gz' in ' '.join(cmd) for cmd in uploads))

    def test_manifest_commit_mismatch_refuses_before_writes(self):
        tmp,root,_=self.make_assets()
        (root/'compatibility-manifest.json').write_text(json.dumps({'helper_version':'0.1.1','commit_sha':'d'*40,'certified_agy_builds':[]}))
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='c'*40), mock.patch.object(publish_release,'gh_json',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'manifest'):
                publish_release.publish(self.args(root))

class PublishedAncestorManifestTest(unittest.TestCase):
    def args(self,root):
        return type('Args',(),{'repo':'drolevar/agy-import','tag':'helper/v0.1.1','commit':'b'*40,'assets_dir':str(root),'notes':'notes.md','title':'title','dry_run':False})()

    def test_descendant_with_new_build_and_reused_version_is_rejected(self):
        tmp=tempfile.TemporaryDirectory(); root=Path(tmp.name)
        (root/'agy-import_0.1.1_linux_amd64.tar.gz').write_bytes(b'asset')
        (root/'SHA256SUMS').write_text(__import__('hashlib').sha256(b'asset').hexdigest()+'  agy-import_0.1.1_linux_amd64.tar.gz\n')
        new_build={'release_tag':'1.5.21','archive_sha256':'d'*64}
        (root/'compatibility-manifest.json').write_text(json.dumps({'helper_version':'0.1.1','commit_sha':'b'*40,'certified_agy_builds':[new_build]}))
        def fake_run(cmd,check=True,mutation=False,dry_run=False):
            if 'download' in cmd:
                target=Path(cmd[cmd.index('--dir')+1])/'compatibility-manifest.json'
                target.write_text(json.dumps({'helper_version':'0.1.1','commit_sha':'a'*40,'certified_agy_builds':[]}))
            return type('CP',(),{'stdout':'','stderr':'','returncode':0})()
        release={'isDraft':False,'targetCommitish':'a'*40,'assets':[{'name':'compatibility-manifest.json'}]}
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='a'*40), mock.patch.object(publish_release,'is_ancestor',return_value=True), mock.patch.object(publish_release,'gh_json',return_value=release), mock.patch.object(publish_release,'run',side_effect=fake_run):
            with self.assertRaisesRegex(RuntimeError,'version reuse'):
                publish_release.publish(self.args(root))
