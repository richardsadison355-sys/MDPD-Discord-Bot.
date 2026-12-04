import unittest,tempfile,shutil,ast
from pathlib import Path
from setup_app import validate,verify_roster,patch_source,FIELDS,RANKS
class SetupTest(unittest.TestCase):
    def test_credentials(self):
        v=dict(zip(FIELDS,['example-token','123456789012345678','123456789012345679','a'*48]))
        validate(v)
        v[FIELDS[3]]='short'
        with self.assertRaises(ValueError): validate(v)
    def test_roster(self):
        row={'discord_id':'123456789012345678','rank':'Cadet','level':0}
        d={'version':1,'role_levels':RANKS,'members':[row]}
        self.assertEqual(verify_roster(d),1)
        d['members'].append(row)
        with self.assertRaises(ValueError): verify_roster(d)
    def test_patch(self):
        original='ROLE_LEVELS={}\ndef db(): pass\nclass Handler:\n    def handle_request(self, method):\n        path=urlparse(self.path).path\n        return path\n'
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); (p/'app.py').write_text(original)
            patch_source(p)
            self.assertEqual((p/'app.py.before-discord.bak').read_text(),original)
            self.assertIn('mdpd_discord.handle', (p/'app.py').read_text())
            ast.parse((p/'app.py').read_text())
            self.assertTrue((p/'mdpd_discord.py').exists())
            with self.assertRaises(ValueError): patch_source(p)
    def test_incompatible(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); (p/'app.py').write_text('print(1)')
            with self.assertRaises(ValueError): patch_source(p)
            self.assertFalse((p/'mdpd_discord.py').exists())
