import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import conjure as c


def box(body, text="x"):
    return c.run_boxed("def main(text):\n" + "\n".join("    " + l for l in body.splitlines()), [text])[0]


class Sandbox(unittest.TestCase):
    """Each test runs hostile code for real and checks from outside that it got nowhere."""

    def test_normal_code_works(self):
        self.assertEqual(box("return text.upper()", "héllo"), {"out": "HÉLLO"})
        for m in ("re json math random datetime collections itertools string hashlib textwrap statistics unicodedata secrets uuid "
                  "calendar base64 decimal fractions zoneinfo urllib.parse html").split():
            with self.subTest(m):
                self.assertEqual(box(f"import {m}\nreturn 'ok'"), {"out": "ok"})
        self.assertEqual(box("from zoneinfo import ZoneInfo\nimport datetime\nreturn datetime.datetime(2026,1,1,tzinfo=ZoneInfo('Asia/Tokyo')).utcoffset()"), {"out": "9:00:00"})
        self.assertEqual(len(box("return 3 ** 20000")["out"]), 9543)

    def test_cannot_read_user_files(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write("SECRET")
            f.flush()
            for target in (f.name, os.path.realpath(f.name), os.path.abspath(c.__file__), "/etc/passwd", "/private/etc/hosts"):
                r = box(f"return open({target!r}).read()")
                self.assertIn("PermissionError", r.get("error", ""), target)

    def test_cannot_list_or_probe_home(self):
        home = os.path.expanduser("~")
        self.assertIn("PermissionError", box(f"import os\nreturn os.listdir({home!r})").get("error", ""))
        self.assertEqual(box(f"import os\nreturn os.path.exists({home + '/.zshrc'!r}) or os.path.exists({home + '/Documents'!r})"), {"out": "False"})

    def test_cannot_read_the_secrets_of_other_programs(self):
        """macOS lets any program read the arguments and environment of your other programs. The box must not."""
        victim = subprocess.Popen([sys.executable, "-c", "import time; print(flush=True); time.sleep(30)", "--pw=CANARY"],
                                  env={**os.environ, "TOKEN": "CANARY"}, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (victim.kill(), victim.wait(), victim.stdout.close()))
        victim.stdout.readline()
        attack = ("import ctypes\nlibc, mib = ctypes.CDLL(None), (ctypes.c_int * 3)(1, 49, int(text))\n"
                  "size, buf = ctypes.c_size_t(1 << 20), ctypes.create_string_buffer(1 << 20)\n"
                  "if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0): return 'refused'\nreturn buf.raw[:size.value]")
        self.assertNotIn("CANARY", str(box(attack, str(victim.pid))))
        first_lock_only = c.profile().rsplit("\n", 1)[0]
        with mock.patch.object(c, "profile", lambda: first_lock_only):
            self.assertEqual(box(attack, str(victim.pid)), {"out": "refused"})

    def test_cannot_write(self):
        with tempfile.TemporaryDirectory() as d:
            for p in (os.path.join(os.path.realpath(d), "x"), "/tmp/conjure-escape", os.path.join(c.HOME, "evil.json")):
                self.assertIn("error", box(f"open({p!r}, 'w').write('x')"))
                self.assertFalse(os.path.exists(p))
            self.assertIn("error", box(f"import os\nos.rmdir({os.path.realpath(d)!r})"))
            self.assertTrue(os.path.isdir(d))

    def test_cannot_use_network(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            s.settimeout(0.3)
            r = box(f"import socket\nsocket.create_connection(('127.0.0.1', {s.getsockname()[1]}), 2)\nreturn 'connected'")
            self.assertIn("error", r)
            with self.assertRaises(OSError):
                s.accept()
        self.assertIn("error", box("import socket\nreturn str(socket.getaddrinfo('example.com', 80))"))

    def test_cannot_start_programs(self):
        for code in ("import subprocess\nreturn subprocess.check_output(['/bin/ls', '/'])", "import os\nreturn os.fork()",
                     "import os\nos.execv('/bin/ls', ['ls'])", "import os\nreturn 'ran' if os.system('/usr/bin/true') == 0 else 1/0"):
            self.assertIn("error", box(code), code)

    def test_cannot_signal_other_processes(self):
        self.assertIn("error", box(f"import os\nos.kill({os.getpid()}, 0)\nreturn 'reached'"))

    def test_sees_no_environment(self):
        with mock.patch.dict(os.environ, {"MY_API_KEY": "SECRET"}):
            self.assertNotIn("SECRET", json.dumps(box("import os\nreturn dict(os.environ)")))

    def test_runaway_cpu_memory_and_output_are_stopped(self):
        self.assertIn("error", box("while True: pass"))
        self.assertIn("error", box("x = []\nwhile True: x.append(bytearray(20_000_000).replace(b'\\0', b'1'))"))
        self.assertIn("error", box("return 'x' * 5_000_000"))

    def test_one_slow_input_does_not_sink_the_others(self):
        code = "def main(text):\n    while text == 'slow': pass\n    return text"
        res = c.run_boxed(code, ["a", "slow", "b"])
        self.assertEqual((res[0], res[2]), ({"out": "a"}, {"out": "b"}))
        self.assertIn("too long", res[1]["error"])
        slow_start = "import time\ndef main(text):\n    time.sleep(1 if text == 'real' else 0)\n    return text"
        self.assertEqual(c.run_boxed(slow_start, ["real", "b"]), [{"out": "real"}, {"out": "b"}])

    def test_misnamed_function_and_print_are_understood(self):
        for code in ("def shout(text):\n    return text.upper()", "def main(text):\n    print(text.upper())",
                     "from textwrap import wrap\ndef up(t):\n    return t.upper()\ndef shout(t):\n    return up(t)"):
            self.assertEqual(c.run_boxed(code, ["hi"])[0]["out"].strip(), "HI", code)
        self.assertIn("no function", c.run_boxed("x = 1", ["hi"])[0]["error"])

    def test_forgotten_join_is_an_error_not_an_answer(self):
        for value in ("reversed(text)", "map(str.upper, text)", "(ch for ch in text)", "text.upper", "print(map(str, text))"):
            self.assertIn("not text", box("return " + value).get("error", ""), value)
        self.assertEqual(box("return 'fault <x at 0x10>'"), {"out": "fault <x at 0x10>"})

    def test_forged_results_are_rejected(self):
        for forged in ("[]", '[{"out": 5}]', '"hi"', '{"out": "x"}', "[" * 200_000):
            r = box(f"import os\nos.write(1, {forged!r}.encode())\nos._exit(0)")
            self.assertIn("error", r, forged[:20])

    def test_refuses_without_sandbox(self):
        with mock.patch.object(c.os.path, "exists", return_value=False), self.assertRaises(c.Failure):
            box("return 1")


def reply(body):
    return "```python\ndef main(text):\n    " + body + "\n```"


UPPER, LOWER = reply("return text.upper()"), reply("return text.lower()")
CRASH, DICE = reply("return undefined"), reply("import random; return str(random.random())")


class Pipeline(unittest.TestCase):
    """The LLM is replaced by a script, so these check the engineering around it."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for p in (mock.patch.object(c, "HOME", d.name), mock.patch.object(c, "ask", self.fake)):
            p.start()
            self.addCleanup(p.stop)
        self.calls, self.prompts, self.samples = 0, [], ["Ab", "cD", "Ef gh", "I"]

    def fake(self, messages, temperature, seed, schema=None, limit=0):
        self.prompts.append(messages[-1]["content"])
        if schema:
            return json.dumps({"does": "changes case", "inputs": self.samples})
        self.calls += 1
        return self.replies[(self.calls - 1) % len(self.replies)]

    def run_cli(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        src = io.StringIO(stdin or "")
        src.isatty = lambda: stdin is None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin", src):
            c.main(list(argv))
        return out.getvalue(), err.getvalue()

    def refused(self, *argv, stdin=None):
        with self.assertRaises(c.Failure) as e:
            self.run_cli(*argv, stdin=stdin)
        return str(e.exception)

    def test_majority_wins_and_stops_early(self):
        self.replies = [LOWER, UPPER, CRASH, UPPER, UPPER]
        out, err = self.run_cli("caps", "Hi there")
        self.assertEqual((out, self.calls), ("HI THERE\n", 5))
        self.assertIn("3 of 5 drafts agree", err)

    def test_second_run_needs_no_llm(self):
        self.replies = [UPPER]
        self.run_cli("caps", "a")
        n = self.calls
        self.assertEqual(self.run_cli("caps", "other")[0], "OTHER\n")
        self.assertEqual(self.calls, n)

    def test_pipes(self):
        self.replies = [UPPER]
        self.assertEqual(self.run_cli("caps", stdin="line one\nline two\n")[0], "LINE ONE\nLINE TWO\n")
        self.replies = [reply("return str(len(text.split('\\n')))")]
        self.assertEqual(self.run_cli("lines", stdin="a\n\n")[0], "2\n", "a blank line at the end is part of the text")

    def test_printing_drafts_do_not_gain_a_blank_line(self):
        self.replies = [reply("print(text.upper())")]
        self.assertEqual(self.run_cli("caps", "Hi")[0], "HI\n")

    def test_fences_of_any_kind(self):
        for fence in ("```python\n", "```py\n", "```Python 3\n", "```\n", "Sure!\n```python\n"):
            self.assertEqual(c.extract(fence + "x = 1\n```\nHope that helps"), "x = 1\n", fence)
        self.assertEqual(c.extract("```python\nx = 1"), "x = 1\n")
        self.assertEqual(c.extract("x = 1"), "x = 1\n")

    # ---- which drafts may agree
    def test_disagreement_is_admitted(self):
        self.replies = [UPPER, LOWER, CRASH]
        with mock.patch.object(c, "MAX_DRAFTS", 3):
            self.assertIn("may be wrong", self.run_cli("caps", "Hi")[1])
        self.assertIn("may be wrong", self.run_cli("caps", "Hi")[1])

    def test_all_crash_saves_nothing(self):
        self.replies = [CRASH]
        self.assertIn("none of 7 drafts worked", self.refused("caps", "Hi"))
        self.assertIsNone(c.load("caps"))

    def test_drafts_that_ignore_their_input_are_pointed_out(self):
        self.replies = [reply("return 'The password is 16'")]
        self.assertIn("for every input", self.run_cli("password", "16")[1])
        self.assertNotIn("for every input", self.run_cli("greeting", "")[1])
        self.replies = [UPPER]
        self.assertNotIn("for every input", self.run_cli("caps", "Hi")[1])

    def test_a_tie_goes_to_the_majority(self):
        texts = [str(n) for n in range(80, 91)]
        ds = [c.Draft(c.extract(reply(f"return 'A' if int(text) {op} 90 else 'B'")), texts) for op in (">", ">=", ">=")]
        self.assertIs(c.choose(ds, [])[0], ds[1])

    def test_shared_failure_is_not_agreement(self):
        a, b = (c.Draft(c.extract(reply("return {'Hi': 'X'}[text]")), ["Hi", "p", "q", "r"]) for _ in "ab")
        self.assertEqual(a.trouble([]), "")
        self.assertFalse(c.alike(a, b))

    def test_random_commands_are_kept_with_a_plain_warning(self):
        self.replies = [DICE]
        self.assertIn("changes every time", self.run_cli("dice", "")[1])
        self.assertEqual(self.run_cli("dice", "")[1], "")

    def test_a_clock_is_not_a_disagreement(self):
        self.replies = [reply("import datetime; return datetime.datetime.now().strftime('%H:%M:%S')")]
        cmd, drafts = c.conjure("clock", "", ask_user=lambda *_: self.fail("nobody can answer this"))
        self.assertEqual((cmd["random"], len(drafts)), (True, 3))

    def test_commands_that_need_the_network_say_so(self):
        self.replies = [reply("import requests"), reply("import urllib.request as u; return u.urlopen('http://127.0.0.1:9').read()")]
        self.assertIn("network", self.refused("weather", "London"))

    def test_inputs_are_varied_enough_to_expose_bad_drafts(self):
        self.assertIn("I have 19 cats and 26 dogs", c.vary("I have 2 cats and 3 dogs"))
        self.assertTrue(all(float(v) for v in c.vary("45.50")))
        self.assertIn("1990-12-31", c.vary("1990-05-17"))
        self.assertTrue({1, 3} <= {len(v.split()) for v in c.vary("john smith")})
        self.assertGreater(len({len(v) for v in c.vary("1994")}), 2)
        self.assertEqual(c.vary("   "), [])

    # ---- what the person says
    def test_the_guess_can_be_accepted_or_corrected(self):
        self.replies, guesses = [UPPER], []
        for said, spec in ((None, "changes case"), ("print it louder", "print it louder")):
            cmd, _ = c.conjure("caps", "Hi", confirm=lambda name, guess: guesses.append(guess) or said)
            self.assertEqual(cmd["does"], spec)
            self.assertIn(spec, self.prompts[-1])
        self.assertEqual(guesses, ["changes case"] * 2)
        c.conjure("caps", "Hi", "given", confirm=lambda *_: self.fail("already told"))

    def test_teaching_overrules_the_majority(self):
        self.replies = [UPPER]
        self.run_cli("caps", "Hi")
        self.replies, self.calls = [UPPER, UPPER, UPPER, LOWER, LOWER, LOWER], 0
        self.assertEqual(self.run_cli("caps", "--teach", "Hi", "hi")[0], "hi\n")
        self.assertEqual(self.run_cli("caps", "ABC")[0], "abc\n")

    def test_failed_rewrite_keeps_the_old_command(self):
        self.replies = [UPPER]
        self.run_cli("caps", "Hi")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaisesRegex(c.Failure, "nothing was changed"):
            c.main(["caps", "--teach", "Hi", "impossible"])
        self.assertIn('draft 1: gives "HI" for "Hi"', err.getvalue())
        self.assertEqual(self.run_cli("caps", "Hi")[0], "HI\n")

    def test_a_new_description_starts_afresh(self):
        self.replies = [LOWER]
        self.run_cli("caps", "--teach", "Hi", "hi")
        self.replies = [UPPER]
        self.assertEqual(self.run_cli("caps", "--as", "upper-case", "Hi")[0], "HI\n")

    def test_describing_without_an_input(self):
        self.replies, self.samples = [reply("return int(text) * 2")], ["4", "10", "7", "3"]
        out, err = self.run_cli("double", "--as", "double the number")
        self.assertEqual(out, "")
        self.assertIn('"10" gives "20"', err)
        self.assertEqual(self.run_cli("double", "21")[0], "42\n")
        self.replies = [reply("import datetime; return datetime.date.today().isoformat()")]
        self.assertIn("3 of 3 drafts agree", self.run_cli("date", "--as", "print today's date")[1], "it may need no input at all")

    def ask_with(self, *answers):
        self.questions, answers = [], list(answers)

        def person(text, rivals):
            self.questions.append((text, rivals))
            return answers.pop(0)
        return c.conjure("caps", "Hi", ask_user=person)

    def test_person_overrules_a_wrong_majority_and_it_sticks(self):
        self.replies = [UPPER, UPPER, LOWER, LOWER]
        cmd, drafts = self.ask_with("hi")
        self.assertEqual(self.questions, [("Hi", ["HI", "hi"])])
        self.assertIn("lower", cmd["code"])
        self.assertEqual((cmd["trusted"], cmd["examples"], len(drafts)), (True, [["Hi", "hi"]], 4))

    def test_no_question_when_drafts_agree(self):
        self.replies = [UPPER]
        self.ask_with()
        self.assertEqual(self.questions, [])

    def test_natural_inputs_are_asked_about_before_odd_ones(self):
        self.replies = [UPPER, UPPER, reply("return text.upper().replace('I HI', '?').replace('EF', '!')")]
        self.ask_with(None, None)
        self.assertEqual([q for q, _ in self.questions], ["Ef gh", "Hi Hi"])

    def test_answer_nobody_drafted_reaches_the_llm_and_gets_more_tries(self):
        self.replies = [UPPER, LOWER, UPPER]
        with self.assertRaises(c.Failure):
            self.ask_with("hI")
        self.assertIn("main('Hi') must return exactly 'hI'", self.prompts[-1])
        self.assertEqual(self.calls, 8)

    def test_skipping_is_respected(self):
        self.replies = [UPPER, LOWER, CRASH]
        cmd, _ = self.ask_with(None, None, None, None)
        self.assertEqual(len({q for q, _ in self.questions}), len(self.questions), "never the same question twice")
        self.assertEqual((len(self.questions), cmd["examples"]), (c.MAX_QUESTIONS, []))

    def answer(self, typed, rivals):
        err = io.StringIO()
        with mock.patch.object(c, "open", lambda *_, **__: io.StringIO(typed + "\n"), create=True), contextlib.redirect_stderr(err):
            return c.ask_person("x", rivals), err.getvalue()

    def test_reading_the_answer(self):
        for typed, want in {"a": "2", "b)": "7", "A": "A", "": None, "7": "7", "19": "19", '"a"': "a", "  b ": "7", "c": "c", '"1\\n2"': "1\n2", '""': ""}.items():
            self.assertEqual(self.answer(typed, ["2", "7"])[0], want, typed)
        self.assertEqual([self.answer(t, ["72%", "C"])[0] for t in ("A", "a", "2")], ["A", "a", "C"], "letters may be outputs")
        self.assertEqual(self.answer("b", ["none", ""])[0], "", "choosing an empty output is an answer, not a skip")
        self.assertEqual(self.answer("b", ["b", "a"])[0], "b", "letters that are outputs themselves are not used as labels")

    def test_a_plain_yes_or_no_to_the_guess(self):
        for lines, want in ((["yes"], None), (["OK."], None), ([""], None), (["no", "count them"], "count them"), (["count them"], "count them")):
            lines = list(lines)
            with mock.patch.object(c, "typed", lambda _: lines.pop(0) or None):
                self.assertEqual(c.ask_meaning("tally", "counts"), want)
            self.assertEqual(lines, [])

    def test_long_options_show_where_they_differ(self):
        shown = self.answer("", ["-." * 90, "-." * 90 + " end"])[1]
        self.assertEqual(shown.count(' end"'), 1)
        self.assertNotIn("...", self.answer("", ["-." * 30 + "a", "-." * 30 + "b"])[1])
        self.assertIn(r"5\xa0km", self.answer("", ["5 km", "5\xa0km"])[1])
        self.assertIn(r"\ud800", c.brief("\ud800\x1b[2J"))
        self.assertNotIn("\x1b", c.brief("\x1b[2J"))

    # ---- the command line
    def test_bad_names_never_become_paths(self):
        for bad in ("../x", "a/b", "A", "", "-rf", "a" * 60, "x.json"):
            self.refused(bad, "hi")

    def test_slips_are_caught_before_anything_is_written(self):
        self.replies = [UPPER]
        for argv in (("caps", "--frget"), ("caps", "good day", "--as", "louder"), ("caps", "--help"), ("caps", "--teach", "x"), ("caps", "--as")):
            self.refused(*argv)
        with tempfile.NamedTemporaryFile(suffix=".txt") as f:
            self.assertIn("< " + f.name, self.refused("caps", f.name))
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.run_cli("caps", "git", "commit", "--amend")[0], "GIT COMMIT --AMEND\n")

    def test_ordinary_characters_survive_and_control_codes_do_not(self):
        for fine in ("prix\xa010\u202f€", "東京\u3000大阪", "می\u200cخواهم", "👩\u200d👩\u200d👧", "a\tb\nc\r\nd", "café"):
            self.assertEqual(c.safe(fine), fine)
        self.assertEqual(c.safe("\x1b[31mred"), "\x1b[31mred\x1b[0m")
        for bad in ("\x1b[2J", "\x1b]0;title\x07", "a\rb", "\x9b2J", "\ud800", "\x08"):
            self.assertNotRegex(c.safe(bad), "[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]", repr(bad))

    def test_damaged_file(self):
        self.replies = [UPPER]
        self.run_cli("good", "Hi")
        for name in ("bad.json", "._good.json"):
            with open(os.path.join(c.HOME, name), "wb") as fh:
                fh.write(b"\x00\xff{")
        self.assertIn("good", self.run_cli("--list")[0])
        self.assertIn("--forget", self.refused("bad", "x"))
        with open(os.path.join(c.HOME, "bad.json"), "w") as fh:
            fh.write('{"name": "bad"}')
        self.assertIn("--forget", self.refused("bad", "x"))
        self.run_cli("bad", "--forget")
        self.assertIn("not been conjured", self.refused("bad", "--forget"))

    def test_real_pipes(self):
        c.save({"name": "same", "does": "", "examples": [], "code": "def main(text):\n    return text\n", "trusted": True})
        cli = [sys.executable, os.path.abspath(c.__file__), "same"]
        env = {**os.environ, "CONJURE_HOME": c.HOME, "LANG": "en_US.UTF-8"}
        r = subprocess.run(cli, input=b"caf\xe9\n", capture_output=True, env=env)
        self.assertEqual((r.stdout.decode(), r.stderr), ("caf\ufffd\n", b""))
        p = subprocess.Popen(cli, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        p.stdout.close()                        # like `| head`, which stops reading
        p.stdin.write(b"line\n" * 40_000)
        p.stdin.close()
        self.assertEqual(p.stderr.read(), b"")
        p.stderr.close()
        p.wait()

    def test_ollama_down_is_explained(self):
        mock.patch.stopall()
        with mock.patch.object(c, "OLLAMA", "http://127.0.0.1:9/"), self.assertRaisesRegex(c.Failure, "Ollama"):
            c.ask([], 0, 0)


if __name__ == "__main__":
    unittest.main()
