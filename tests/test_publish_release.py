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
        (root/'compatibility-manifest.json').write_text('{}')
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
        with tmp, mock.patch.object(publish_release,'peeled_tag',return_value='a'*40), mock.patch.object(publish_release,'is_ancestor',return_value=True), mock.patch.object(publish_release,'gh_json',return_value=release):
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
