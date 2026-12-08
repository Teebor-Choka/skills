import shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

S = Path(__file__).resolve().parent.parent / "scripts"

AUTO_VTT = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.000 align:start position:0%
we raised<00:00:01.500><c> 42</c><c.colorE5E5E5><00:00:02.000><c> million</c>

00:00:03.000 --> 00:00:03.010 align:start position:0%
we raised 42 million

00:00:03.010 --> 00:00:05.000 align:start position:0%
we raised 42 million
in March 2024

00:00:05.000 --> 00:00:05.010 align:start position:0%
in March 2024

00:01:05.000 --> 00:01:07.000
Alice Smith said "no".
"""


def run(script, *args):
    return subprocess.run([sys.executable, "-I", str(S / script), *args],
                          capture_output=True, text=True)


class Vtt2Txt(unittest.TestCase):
    def test_dedupes_rolling_auto_captions_and_strips_tags(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.vtt"); p.write_text(AUTO_VTT)
            r = run("vtt2txt.py", str(p))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "[00:00:01] we raised 42 million",
            "[00:00:03] in March 2024",
            '[00:01:05] Alice Smith said "no".',
        ])

    def test_empty_input_fails(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.vtt"); p.write_text("WEBVTT\n\n")
            r = run("vtt2txt.py", str(p))
        self.assertNotEqual(r.returncode, 0)


class Coverage(unittest.TestCase):
    def check(self, transcript, summary):
        with tempfile.TemporaryDirectory() as d:
            t, s = Path(d, "t.txt"), Path(d, "s.md")
            t.write_text(transcript); s.write_text(summary)
            return run("check_coverage.py", str(t), str(s))

    def test_reports_missing_number_name_and_quote(self):
        r = self.check('[00:00:01] Alice Smith raised 42 million in 2024 and said "never again"\n',
                       "Raised funds in 2024.")
        self.assertEqual(r.returncode, 1)
        for missing in ("42", "Alice Smith", "never again"):
            self.assertIn(missing, r.stdout)
        self.assertNotIn("2024", r.stdout)

    def test_clean_when_everything_present(self):
        r = self.check("[00:00:01] Alice Smith raised 42 million\n",
                       "Alice Smith raised 42 million.")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_omitted_section_justifies_items(self):
        r = self.check("[00:00:01] Bob said 7 things\n",
                       "Bob spoke.\n\n## Omitted\n- 7: filler count\n")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_sentence_start_filler_before_a_name_is_not_part_of_it(self):
        r = self.check("[00:00:01] But Rich Dad said so. Meet David. Say Warren Buffett won.\n",
                       "Rich Dad, David and Warren Buffett.")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_contractions_and_possessives_are_not_names(self):
        r = self.check("[00:00:01] We think I'm right. That's fair. Azer's way. We'll see.\n",
                       "Azer.")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_comma_separated_names_stay_separate(self):
        r = self.check("[00:00:01] in Tokyo, New York, or Cairo.\n", "Tokyo; New York; Cairo.")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_real_missing_name_at_sentence_start_still_reported(self):
        r = self.check("[00:00:01] Alice Smith left.\n", "Alice left.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Smith", r.stdout)

    def test_sentence_initial_capital_is_not_a_name(self):
        r = self.check("[00:00:01] Today we ship. Then we rest.\n", "We ship and rest.")
        self.assertEqual(r.returncode, 0, r.stdout)


@unittest.skipUnless(shutil.which("jq"), "jq needed")
class FetchPlaylist(unittest.TestCase):
    ENTRIES = ('{"id":"aaa","title":"One","duration":10,"playlist_index":1}\n'
               '{"id":"bbb","title":"Two","duration":20,"playlist_index":2}\n')

    def fetch(self, url, *flags):
        import os
        with tempfile.TemporaryDirectory() as d:
            stub = Path(d, "yt-dlp")
            stub.write_text("#!/bin/sh\ncat <<'EOF'\n" + self.ENTRIES + "EOF\n"); stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "MEDIA_DIGEST_IN_NIX": "1"}
            return subprocess.run(["sh", str(S / "fetch.sh"), url, *flags],
                                  capture_output=True, text=True, env=env)

    def test_playlist_url_lists_entries_instead_of_fetching_one_video(self):
        import json
        r = self.fetch("https://www.youtube.com/playlist?list=PLabc")
        self.assertEqual(r.returncode, 3, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["status"], "playlist")
        self.assertEqual([e["id"] for e in out["entries"]], ["aaa", "bbb"])
        self.assertEqual(out["entries"][0]["url"], "https://www.youtube.com/watch?v=aaa")

    def test_watch_url_with_list_param_is_not_a_playlist(self):
        with tempfile.TemporaryDirectory() as out:
            r = self.fetch("https://www.youtube.com/watch?v=aaa&list=PLabc", "--out", out)
        self.assertNotIn('"playlist"', r.stdout)


class ArchiveUrl(unittest.TestCase):
    def parse(self, url):
        import json
        r = run("archive.py", "parse", url)
        return r, (json.loads(r.stdout) if r.returncode == 0 else None)

    def test_timestamped_snapshot_gives_original_and_date(self):
        for host in ("archive.is", "archive.ph", "archive.today", "archive.md"):
            r, o = self.parse(f"https://{host}/20261114155331/https://example.com/a?x=1")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(o["original"], "https://example.com/a?x=1")
            self.assertEqual(o["snapshot"], "20261114155331")

    def test_newest_has_original_but_no_snapshot_date(self):
        r, o = self.parse("https://archive.ph/newest/https://example.com/a")
        self.assertEqual(o["original"], "https://example.com/a")
        self.assertIsNone(o["snapshot"])

    def test_non_archive_and_short_id_urls_are_not_unwrapped(self):
        for url in ("https://example.com/a", "https://archive.is/AbCd1", "https://archive.org/web/x"):
            r, _ = self.parse(url)
            self.assertEqual(r.returncode, 1, url)

    def test_detects_the_captcha_interstitial(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "p.html")
            p.write_text("<html><title>archive.is</title><h1>One more step</h1>"
                         "<div class='g-recaptcha'></div>Please complete the security check</html>")
            self.assertEqual(run("archive.py", "blocked", str(p)).returncode, 0)
            p.write_text("<html><article><p>" + "Real article text. " * 40 + "</p></article></html>")
            self.assertEqual(run("archive.py", "blocked", str(p)).returncode, 1)


@unittest.skipUnless(shutil.which("jq"), "jq needed")
class FetchTextFile(unittest.TestCase):
    ARCHIVE = "https://archive.is/20260930220519/https://medium.com/pub/a-guide-24c6"
    TEXT = "Title line\n\n" + "A paragraph with a fact, 42 percent. " * 10 + "\n"

    def fetch(self, *flags, stdin=None):
        import os
        env = {**os.environ, "MEDIA_DIGEST_IN_NIX": "1"}
        return subprocess.run(["sh", str(S / "fetch.sh"), *flags],
                              capture_output=True, text=True, env=env, input=stdin)

    def test_saves_text_and_archive_metadata_without_network(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            t = Path(d, "page.txt"); t.write_text(self.TEXT)
            r = self.fetch(self.ARCHIVE, "--text-file", str(t), "--out", f"{d}/o",
                           "--title", "A Guide", "--author", "E. T.", "--date", "20260612")
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual((out["status"], out["source"]), ("ok", "article"))
            m = json.loads(Path(d, "o/meta.json").read_text())
            self.assertEqual(m["kind"], "article")
            self.assertEqual(m["url"], "https://medium.com/pub/a-guide-24c6")
            self.assertEqual(m["archive_url"], self.ARCHIVE)
            self.assertEqual(m["archived_on"], "20260930")
            self.assertEqual((m["title"], m["channel"], m["upload_date"]), ("A Guide", "E. T.", "20260612"))
            self.assertEqual(Path(d, "o/article.txt").read_text(), self.TEXT)
            import hashlib
            self.assertEqual(m["transcript_sha256"], hashlib.sha256(self.TEXT.encode()).hexdigest())

    def test_missing_file_and_missing_flag_value_are_invalid_input(self):
        for args in (["https://example.com/a", "--text-file", "/nonexistent/x.txt"],
                     ["https://example.com/a", "--text-file"],
                     ["https://example.com/a", "--text-file", "-", "--title"]):
            r = self.fetch(*args, stdin="")
            self.assertEqual(r.returncode, 2, (args, r.stderr))
            self.assertIn("invalid_input", r.stdout)

    def test_title_skips_lines_without_letters(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            t = Path(d, "p.txt"); t.write_text("###\n\n# Real Title\n" + "Body text, 7 facts. " * 20)
            r = self.fetch("https://example.com/a", "--text-file", str(t), "--out", f"{d}/o")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(Path(d, "o/meta.json").read_text())["title"], "Real Title")

    def test_reads_stdin_and_rejects_empty_text(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.fetch("https://example.com/a", "--text-file", "-", "--out", f"{d}/o", stdin=self.TEXT)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = self.fetch("https://example.com/a", "--text-file", "-", "--out", f"{d}/e", stdin="  \n")
            self.assertEqual(r.returncode, 1)
            self.assertIn("no_transcript", r.stdout)


@unittest.skipUnless(shutil.which("jq"), "jq needed")
class FetchArchiveSnapshot(unittest.TestCase):
    ARCHIVE = "https://archive.is/20261118152541/https://levelup.example.com/p/kg-92010e"
    CAPTCHA = "<html><h1>One more step</h1><div class='g-recaptcha'></div></html>"
    ARTICLE = "<html><article><p>" + "Real article text, 42 percent. " * 20 + "</p></article></html>"
    TRAF = ('#!/bin/sh\ncase " $* " in *" --json "*) '
            'printf \'{"title":"KG Title","author":"F. Khan","hostname":"levelup.example.com","date":"2026-08-26","raw_text":"%s"}\' "$(printf \'x%.0s\' $(seq 1 300))";;'
            ' *) echo "# KG Title"; echo "body text";; esac\n')

    def fetch(self, url, html, *flags, article=True, ytdlp="", traf=None, prefill=False):
        import os
        with tempfile.TemporaryDirectory() as d:
            for name, body in (("yt-dlp", f"#!/bin/sh\n{ytdlp}exit 1\n"), ("trafilatura", traf or self.TRAF),
                               ("curl", "#!/bin/sh\nwhile [ $# -gt 0 ]; do [ \"$1\" = -o ] && o=$2; shift; done\n"
                                f"cat >\"$o\" <<'EOF'\n{html}\nEOF\n")):
                Path(d, name).write_text(body); Path(d, name).chmod(0o755)
            out = Path(d, "out")
            if prefill:
                out.mkdir(); (out / "article.txt").write_text("old"); (out / "meta.json").write_text("{}")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "MEDIA_DIGEST_IN_NIX": "1"}
            r = subprocess.run(["sh", str(S / "fetch.sh"), url, *(["--article"] if article else []), "--out", str(out), *flags],
                               capture_output=True, text=True, env=env)
            meta = out / "meta.json"
            import json
            return r, (json.loads(meta.read_text()) if meta.exists() else None), (out / "article.txt").exists()

    def test_captcha_is_reported_as_blocked_and_never_bypassed(self):
        import json
        r, meta, saved = self.fetch(self.ARCHIVE, self.CAPTCHA)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["status"], "blocked")
        self.assertIn("--text-file", r.stderr)
        self.assertFalse(saved)

    def test_readable_snapshot_keeps_original_url_and_archive_info(self):
        import json
        r, meta, saved = self.fetch(self.ARCHIVE, self.ARTICLE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["status"], "ok")
        self.assertTrue(saved)
        self.assertEqual(meta["url"], "https://levelup.example.com/p/kg-92010e")
        self.assertEqual((meta["archive_url"], meta["archived_on"]), (self.ARCHIVE, "20261118"))
        self.assertEqual((meta["title"], meta["channel"], meta["upload_date"]), ("KG Title", "F. Khan", "20260826"))

    def test_bare_archive_url_skips_yt_dlp_and_points_to_text_file(self):
        import json
        r, meta, saved = self.fetch(self.ARCHIVE, self.CAPTCHA, article=False,
                                    ytdlp="echo 'ERROR: HTTP Error 403: Forbidden' >&2\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["status"], "blocked")
        self.assertIn("--text-file", r.stderr)
        self.assertNotIn("--cookies", r.stderr)

    def test_empty_extraction_is_no_transcript_and_saves_nothing(self):
        r, meta, saved = self.fetch(self.ARCHIVE, self.ARTICLE, traf="#!/bin/sh\nexit 0\n")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("no_transcript", r.stdout)
        self.assertFalse(saved)
        self.assertIsNone(meta)

    def test_empty_snapshot_is_blocked(self):
        r, meta, saved = self.fetch(self.ARCHIVE, "")
        self.assertEqual(r.returncode, 1)
        self.assertIn('"blocked"', r.stdout)

    def test_cached_directory_wins_over_a_captcha(self):
        r, meta, saved = self.fetch(self.ARCHIVE, self.CAPTCHA, prefill=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"cached"', r.stdout)

    def test_newest_snapshot_has_null_archived_on(self):
        r, meta, saved = self.fetch("https://archive.ph/newest/https://example.com/post", self.ARTICLE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(meta["archived_on"])
        self.assertEqual(meta["url"], "https://example.com/post")

    def test_plain_article_url_has_no_archive_fields(self):
        r, meta, saved = self.fetch("https://example.com/post", self.ARTICLE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(meta["url"], "https://example.com/post")
        self.assertNotIn("archive_url", meta)


class LinkTimestamps(unittest.TestCase):
    def link(self, text, meta):
        import json
        with tempfile.TemporaryDirectory() as d:
            sm, mt = Path(d, "s.md"), Path(d, "meta.json")
            sm.write_text(text); mt.write_text(json.dumps(meta))
            r = run("link_timestamps.py", str(sm), str(mt))
            return r, sm.read_text()

    YT = {"extractor": "Youtube", "url": "https://www.youtube.com/watch?v=abc123"}

    def test_youtube_point_and_range(self):
        r, out = self.link("A [00:01:05] b [00:02:00–00:03:00] c", self.YT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[00:01:05](https://www.youtube.com/watch?v=abc123&t=65s)", out)
        self.assertIn("[00:02:00–00:03:00](https://www.youtube.com/watch?v=abc123&t=120s)", out)

    def test_idempotent(self):
        _, once = self.link("x [00:00:09] y", self.YT)
        _, twice = self.link(once, self.YT)
        self.assertEqual(once, twice)

    def test_vimeo_fragment(self):
        _, out = self.link("[00:00:10]", {"extractor": "Vimeo", "url": "https://vimeo.com/123"})
        self.assertIn("(https://vimeo.com/123#t=10s)", out)

    def test_unknown_site_and_article_unchanged(self):
        for meta in ({"extractor": "Generic", "url": "https://x.org/v"},
                     {"extractor": "trafilatura", "url": "https://x.org/a"}):
            _, out = self.link("see [00:00:10]", meta)
            self.assertEqual(out, "see [00:00:10]")


if __name__ == "__main__":
    unittest.main()
