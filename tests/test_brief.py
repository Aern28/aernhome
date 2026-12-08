# created-by: opus
# created: 2026-11-01
# purpose: Brief page + API: post an entry, list it, mark read/useful/skip/note, reject non-brief ids
# lifespan: helper
# project: digest-synthesis
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = _TMP

import app as nexus_app  # noqa: E402


class BriefTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        nexus_app.init_db()
        nexus_app.init_nexus_db()
        cls.c = nexus_app.app.test_client()

    def post_entry(self, source="brief-market", title="Hiyori ran", body="**EB01-013** $2.96 -> $17.58"):
        r = self.c.post("/api/nexus/feed", json={"source": source, "title": title, "body": body, "tag": "market"})
        self.assertEqual(r.status_code, 200)
        return r.get_json()["id"]

    def test_flow(self):
        fid = self.post_entry()
        other = self.post_entry(source="optcg", title="digest")
        page = self.c.get("/nexus/brief")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Hiyori ran", html)
        self.assertIn("<strong>EB01-013</strong>", html)
        # 12/08: a raw digest shows only as a link in the "New this week" strip, never as
        # a markable brief entry
        self.assertIn('href="/nexus/feed/optcg"', html)
        self.assertEqual(html.count('class="br-entry'), 1)
        beat_html = self.c.get("/nexus/brief?beat=market").get_data(as_text=True)
        self.assertNotIn('href="/nexus/feed/optcg"', beat_html)  # strip is on All only

        items = self.c.get("/api/nexus/brief?unread=1").get_json()["items"]
        self.assertEqual([i["id"] for i in items], [fid])
        self.assertEqual(items[0]["beat"], "market")

        self.assertTrue(self.c.post("/api/nexus/brief/mark", json={"id": fid, "verdict": "skip", "read": True,
                                                                    "note": "don't care about promos"}).get_json()["ok"])
        self.assertEqual(self.c.get("/api/nexus/brief?unread=1").get_json()["items"], [])
        it = self.c.get("/api/nexus/brief?beat=market").get_json()["items"][0]
        self.assertEqual((it["verdict"], it["note"]), ("skip", "don't care about promos"))
        self.assertIsNotNone(it["read_at"])

        # clearing the verdict leaves read + note alone
        self.c.post("/api/nexus/brief/mark", json={"id": fid, "verdict": ""})
        it = self.c.get("/api/nexus/brief?beat=market").get_json()["items"][0]
        self.assertEqual((it["verdict"], it["note"]), (None, "don't care about promos"))

        bad = self.c.post("/api/nexus/brief/mark", json={"id": other, "read": True})
        self.assertEqual(bad.status_code, 400)
        bad = self.c.post("/api/nexus/brief/mark", json={"id": fid, "verdict": "love"})
        self.assertEqual(bad.status_code, 400)

    def test_sources_tab_replaces_feed(self):
        self.post_entry(source="optcg", title="Raw digest line", body="x")
        self.post_entry(title="Edited line")
        r = self.c.get("/nexus/feed")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/nexus/brief?beat=sources"))
        html = self.c.get("/nexus/brief?beat=sources").get_data(as_text=True)
        self.assertIn("Raw digest line", html)
        self.assertNotIn("Edited line", html)  # brief entries stay on the beat tabs
        self.assertNotIn('href="/nexus/feed"', html)  # nav no longer has a separate Feed page

    def test_read_tab_pills(self):
        # 12/08: one filter row on every Read page, Notebook included
        for path in ("/nexus/brief", "/nexus/brief?beat=sources", "/nexus/feed/aernbot"):
            html = self.c.get(path).get_data(as_text=True)
            self.assertIn('class="rd-tabs"', html, path)
            self.assertIn('href="/nexus/feed/aernbot"', html, path)
            self.assertIn('href="/nexus/brief?beat=health"', html, path)

    def test_digest_strip_drops_old(self):
        import nexus_writes
        with nexus_app.app.test_request_context():
            orig = nexus_writes.feed_sources
            nexus_writes.feed_sources = lambda per_source=1: {
                "resp": [{"title": "Resp new", "created_at": "2999-01-01 13:00:00"}],
                "optcg": [{"title": "Old", "created_at": "2001-01-01 00:00:00"}],
                "brief-market": [{"title": "Edited", "created_at": "2999-01-01 00:00:00"}]}
            try:
                rows = [d for d in nexus_app._digest_strip() if d["href"] != "/nexus/feed/aernbot"]
            finally:
                nexus_writes.feed_sources = orig
        self.assertEqual([(d["title"], d["href"]) for d in rows], [("Resp new", "/nexus/feed/resp")])

    def test_public_tunnel_refused(self):
        r = self.c.get("/nexus/brief", headers={"CF-Connecting-IP": "1.2.3.4"})
        self.assertEqual(r.status_code, 404)
        r = self.c.post("/api/nexus/brief/mark", json={"id": 1, "read": True}, headers={"CF-Connecting-IP": "1.2.3.4"})
        self.assertEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main()
