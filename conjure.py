#!/usr/bin/env python3
"""conjure: run commands that do not exist yet. Your local LLM writes them on first use.

  python3 conjure.py vowel-count "good day"     a new command: it shows its guess, you press Enter or correct it
  python3 conjure.py vowel-count hello          from then on it is ordinary code and runs at once
  python3 conjure.py longest-word < notes.txt   reads piped text too, so commands chain with |
  python3 conjure.py shout --as 'upper-case, add !' 'good day'    say what it should do (starts it afresh)
  python3 conjure.py shout --teach 'hi' 'HI!'   correct it: the rewrite must pass your example
  python3 conjure.py shout --show               see the code (--forget deletes it)
  python3 conjure.py --list                     everything conjured so far

It writes several drafts and keeps the behaviour that three of them share. If they disagree it asks you up to two
short questions. Without an answer it keeps its best guess and says so. A clear --as gives better code than a name alone.

The LLM (Ollama) runs on this computer. The code it writes runs in a macOS sandbox: it cannot read your files, write
anything, start programs, use the network or look at your other programs. It sees the text you give it, the clock and
basic facts such as this computer's name.
"""
import collections
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import termios
import time
import urllib.error
import urllib.request

HOME = os.environ.get("CONJURE_HOME") or os.path.join(os.path.dirname(os.path.realpath(__file__)), "conjured")
MODEL = os.environ.get("CONJURE_MODEL", "llama3.2")
OLLAMA = "http://127.0.0.1:11434/api/chat"
NAME = re.compile(r"[a-z][a-z0-9-]{0,40}")
OPTIONS = {"--as", "--teach", "--show", "--forget"}
AGREE, MAX_DRAFTS, MAX_QUESTIONS = 3, 7, 2  # stop once 3 drafts behave alike; an answer from the person buys 5 more drafts
CPU_S, WALL_S, MEMORY_MB, OUTPUT_MB = 5, 10, 400, 1
LIMITS = "Commands cannot use files, the network or add-on packages."


class Failure(Exception):
    """Something to tell the user in one line."""


# ---- the box: everything the LLM writes runs here and nowhere else

RUNNER = f"""
import contextlib, io, json, re, resource, signal, sys, types
for limit, value in ((resource.RLIMIT_CPU, {CPU_S}), (resource.RLIMIT_FSIZE, {OUTPUT_MB} << 20), (resource.RLIMIT_CORE, 0)):
    resource.setrlimit(limit, (value, value))
if hasattr(sys, "set_int_max_str_digits"):
    sys.set_int_max_str_digits(0)
class TooSlow(BaseException):
    pass
def ring(*_):
    raise TooSlow("took too long")
signal.signal(signal.SIGALRM, ring)
job = json.load(sys.stdin)
real = sys.stdout
failed = lambda e: {{"error": f"{{type(e).__name__}}: {{e}}"[:300]}}
results = []
try:
    space = {{"__name__": "conjured"}}
    with contextlib.redirect_stdout(io.StringIO()):
        exec(compile(job["code"], "command", "exec"), space)
    # Small models sometimes name the function after the command, or print instead of returning. Both are fine.
    own = [f for f in space.values() if isinstance(f, types.FunctionType) and f.__module__ == "conjured"]
    if not own:
        raise NameError("the draft has no function in it")
    run = space["main"] if space.get("main") in own else own[-1]
    for text in job["texts"]:
        printed = io.StringIO()
        try:
            signal.setitimer(signal.ITIMER_REAL, job["each"] if results else job["first"])
            with contextlib.redirect_stdout(printed):
                value = run(text)
            out = printed.getvalue() if value is None else str(value)
            if not isinstance(value, str) and re.search("<.* at 0x", out):
                raise TypeError("returned an object, not text")
            results.append({{"out": out}})
        except BaseException as e:
            results.append(failed(e))
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
except BaseException as e:
    results = [failed(e)] * len(job["texts"])
json.dump(results, real)
"""


def python():
    """The real interpreter behind any virtual environment, and the folder it is installed in."""
    return (os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable), os.path.realpath(sys.base_prefix))


def profile():
    """Deny everything, then allow reading Python itself and the system libraries it needs."""
    exe, base = python()
    inner = os.path.join(base, "Resources/Python.app/Contents/MacOS/Python")     # Mac builds of Python start this one
    parents = set()
    for p in (exe, base):
        while p != "/":
            p = os.path.dirname(p)
            parents.add(p)
    lit = lambda kind, paths: " ".join(f"({kind} {json.dumps(x)})" for x in paths)
    system = ["/usr/lib", "/System/Library", "/System/Volumes/Preboot/Cryptexes", "/usr/share/zoneinfo",
              "/usr/share/zoneinfo.default", "/private/var/db/timezone"]
    # The two denies after sysctl-read stop code from reading the arguments and environment (so, passwords) of other
    # programs. The last line is only an extra: it keeps out ctypes, except in Pythons that have it built in.
    return f"""(version 1)(deny default)
(allow process-exec {lit("literal", [exe, inner])})
(allow file-read* {lit("subpath", [os.path.join(base, d) for d in ("lib", "Resources", "Frameworks", "share/zoneinfo")] + system)}
  {lit("literal", [exe, base, os.path.join(base, "Python"), os.path.join(base, "Python3"), "/", "/dev/null", "/dev/urandom", "/dev/random", "/private/etc/localtime"])})
(allow file-read-metadata {lit("literal", sorted(parents) + ["/etc", "/var", "/private/etc"])})
(allow sysctl-read)
(deny sysctl-read (sysctl-name-prefix "kern.proc"))
(deny process-info*)
(deny file-read* (regex #"/_ctypes" #"/site-packages/"))"""


def run_boxed(code, texts):
    """Run main(text) for each text. Returns a list of {"out": str} or {"error": str}."""
    if not os.path.exists("/usr/bin/sandbox-exec"):
        raise Failure("this needs the macOS sandbox; refusing to run generated code without it")
    fail = lambda why: [{"error": why}] * len(texts)
    with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as out:
        # A real run gets seconds. In a trial the real input gets two, and the other inputs share what is left.
        limits = {"first": 2, "each": min(0.3, 2 / len(texts))} if len(texts) > 1 else {"first": CPU_S - 1}
        inp.write(json.dumps({"code": code, "texts": texts, **limits}).encode())
        inp.seek(0)
        proc = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile(), python()[0], "-S", "-s", "-B", "-c", RUNNER],
                                stdin=inp, stdout=out, stderr=subprocess.DEVNULL, cwd="/", close_fds=True,
                                env={"PYTHONHASHSEED": "0", "PYTHONUTF8": "1"}, start_new_session=True)
        try:
            start, tick = time.monotonic(), 0
            while True:
                try:
                    proc.wait(0.02)
                    break
                except subprocess.TimeoutExpired:
                    tick += 1
                if time.monotonic() - start > WALL_S:
                    return fail("took too long")
                if tick % 5 == 0:
                    rss = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(proc.pid)], capture_output=True, text=True).stdout
                    if int(rss.strip() or 0) > MEMORY_MB * 1024:
                        return fail("used too much memory")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        out.seek(0)
        try:
            res = json.loads(out.read())
        except (ValueError, RecursionError):
            return fail("crashed or hit a limit")
    ok = isinstance(res, list) and len(res) == len(texts) and all(
        isinstance(r, dict) and any(isinstance(r.get(k), str) for k in ("out", "error")) for r in res)
    return res if ok else fail("returned nonsense")


# ---- the LLM

def ask(messages, temperature, seed, schema=None, limit=600):
    body = {"model": MODEL, "messages": messages, "stream": False, "keep_alive": "10m",
            "options": {"temperature": temperature, "seed": seed, "num_predict": limit, "num_ctx": 4096}}
    if schema:
        body["format"] = schema
    req = urllib.request.Request(OLLAMA, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=180) as r:
            return json.load(r)["message"]["content"]
    except urllib.error.HTTPError as e:
        raise Failure(f"Ollama said: {e.read().decode(errors='replace')[:200]}")
    except OSError:
        raise Failure("cannot reach Ollama; open the Ollama app and try again")


PLAN = {"type": "object", "required": ["does", "inputs"], "properties": {
    "does": {"type": "string"}, "inputs": {"type": "array", "items": {"type": "string"}, "minItems": 4, "maxItems": 6}}}

CODER = """You write tiny commands as one Python function.
Define exactly `def main(text):`. `text` is one string holding the whole input. Return the output as a string.
Use only the Python standard library. Never use files, the network, input() or print().
If the input is a number, convert it with int() or float() first. Reply with one Python code block and nothing else."""

# With this worked example 36 of 48 practice drafts were right, without it 30 (which could be chance)
EXAMPLE = [{"role": "user", "content": "Write the command `shout`. It should: print the text in upper case, followed by an exclamation mark\n"
                                       "Example input: 'good day'"},
           {"role": "assistant", "content": '```python\ndef main(text):\n    return text.upper() + "!"\n```'}]


def make_plan(name, wish, text):
    """Ask what the command means, and for sample inputs. Not for expected outputs: small models get those wrong."""
    prompt = (f"A command-line tool is called `{name}`. {('It should: ' + wish) if wish else ''}\n"
              + (f"Someone runs it on this input: {text[:200]!r}\n" if text else "") +
              "Give `does`: one sentence saying what a tool with that name does with any input. Do not mention this input or its result. "
              "Give `inputs`: 5 short, varied, realistic inputs" + (" in the same style as that one." if text else "."))
    try:
        plan = json.loads(ask([{"role": "user", "content": prompt}], 0.3, 1, PLAN, 300))
        return wish or str(plan["does"]) or name, [str(i)[:500] for i in plan["inputs"]][:6]
    except (ValueError, KeyError, TypeError):
        return wish or name, []


def vary(text):
    """Mechanical variations of the real input. The LLM's own samples look too alike to tell drafts apart."""
    text = text[:500].strip()
    if re.fullmatch(r"-?[0-9]{1,15}", text):
        n = int(text)
        return [str(v) for v in (n + 1, abs(n) * 2 + 1, abs(n) // 3 + 1, 1, 7, 10)]
    if re.fullmatch(r"-?[0-9]{1,12}\.[0-9]{1,6}", text):
        x = abs(float(text))
        return [str(round(v, 2)) for v in (x + 1, x * 2 + 1, x / 3 + 1, 0.5, 7.25, 10)]
    words = text.split()
    if not words:
        return []
    return [words[0], text + " " + words[0], text + " " + " ".join(words[::-1]), words[0][0], text + "ab", text.upper(), text.lower(),
            re.sub(r"([0-9]{4})-[0-9]{2}-[0-9]{2}", r"\1-12-31", text), re.sub(r"[0-9]{1,9}", lambda m: str(int(m[0]) * 7 + 5), text)]


def extract(reply):
    m = re.search(r"```[^\n`]*\n(.*?)(?:```|\Z)", reply, re.S)
    return (m.group(1) if m else reply).strip() + "\n"


def write_draft(name, does, text, examples, seed):
    prompt = f"Write the command `{name}`. It should: {does}\nExample input: {text[:200]!r}"
    for i, o in examples:
        prompt += f"\nmain({i!r}) must return exactly {o!r}"
    return extract(ask([{"role": "system", "content": CODER}, *EXAMPLE, {"role": "user", "content": prompt}],
                       0.2 if seed == 0 else 0.7, seed))


# ---- choosing between drafts

class Draft:
    """One attempt, run on every trial input."""

    def __init__(self, code, texts):
        self.code, self.text = code, texts[0]
        first = run_boxed(code, texts)
        if re.search(r"now\(|today\(|\btime\b", code):
            time.sleep(1)                       # long enough to see a clock move
        again = run_boxed(code, texts)
        self.error = first[0].get("error")
        self.out = {t: r["out"].rstrip() if "out" in r else None for t, r in zip(texts, first)}       # None where it failed
        # Dice rolls and clocks differ between runs, so comparing their outputs would mean nothing
        self.random = any("out" in a and "out" in b and a["out"] != b["out"] for a, b in zip(first, again))

    def trouble(self, examples):
        """Why this draft cannot be used. Empty if it can."""
        if self.error:
            return self.error[:90]
        bad = next((i for i, o in examples if self.out[i] != o.rstrip()), None)
        return "" if bad is None else f"fails on {brief(bad)}" if self.out[bad] is None else f"gives {brief(self.out[bad])} for {brief(bad)}"


def alike(a, b):
    """Same answer on the real input and on at least 9 in 10 of the inputs both can handle, and enough of those."""
    if a.random or b.random:
        return a.random and b.random
    both = [t for t in a.out if a.out[t] is not None and b.out[t] is not None]
    same = sum(a.out[t] == b.out[t] for t in both)
    return a.out[a.text] == b.out[b.text] and len(both) >= min(3, len(a.out)) and same >= 0.9 * len(both)


def choose(drafts, examples):
    """The draft whose behaviour most others share, and how many share it (itself included)."""
    good = [d for d in drafts if not d.trouble(examples)]
    if not good:
        return None, 0
    votes = [1 + sum(alike(d, e) for e in good if e is not d) for d in good]
    shared = [sum(o is not None and o == e.out[t] for e in good for t, o in d.out.items()) for d in good]
    best = max(range(len(good)), key=lambda i: (votes[i], shared[i], -i))      # on a tie, side with the majority input by input
    return good[best], votes[best]


def dispute(drafts, examples, asked, samples):
    """An input the drafts disagree on, with the rival outputs, most common first. Best is the input the person really
    typed, then a natural one, then whichever splits the drafts most evenly."""
    good, best = [d for d in drafts if not d.trouble(examples) and not d.random], None
    for t in good[0].out if good else ():
        counts = collections.Counter(d.out[t] for d in good if d.out[t] is not None)
        mine = t == good[0].text
        if len(counts) < 2 or t in asked or len(t) > 80 or "\n" in t or not (t.strip() or mine):
            continue
        rivals = [o for o, _ in counts.most_common(4)]
        rank = (not mine, t not in samples, counts[rivals[0]] / sum(counts.values()))
        if best is None or rank < best[0]:
            best = rank, t, rivals
    return best and best[1:]


def conjure(name, text, wish="", examples=(), say=lambda s: None, ask_user=None, confirm=None):
    """Write the command. `text` is None if it was only described; a made-up input then stands in for the real one."""
    does, samples = make_plan(name, wish, text)
    if confirm and not wish:
        wish = confirm(name, does)
        if wish:
            does, samples = make_plan(name, wish, text)
    else:
        say(f"{name}: {does}")
    text = text if text is not None else (samples or [""])[0]
    examples = [list(e) for e in examples]
    texts = list(dict.fromkeys([text, *(i for i, _ in examples), *samples, *vary(text)]))
    drafts, best, votes, asked = [], None, 0, set()
    need, budget = 2 if examples else AGREE, MAX_DRAFTS             # an example from the person is worth a vote
    while len(drafts) < budget:
        d = Draft(write_draft(name, does, text, examples, len(drafts)), texts)
        drafts.append(d)
        say(f"  draft {len(drafts)}: {d.trouble(examples) or 'works'}")
        best, votes = choose(drafts, examples)
        while ask_user and votes < need and len(drafts) >= AGREE and len(asked) < MAX_QUESTIONS:
            question = dispute(drafts, examples, asked, samples)
            if not question:
                break
            asked.add(question[0])
            answer = ask_user(*question)
            if answer is not None:
                examples.append([question[0], answer])
                need, budget = 2, len(drafts) + 5
                best, votes = choose(drafts, examples)
        if votes >= need:
            break
    if not best:
        if examples:
            raise Failure(f"none of {len(drafts)} drafts passes all your examples (" + ", ".join(f"{brief(i)} gives {brief(o)}" for i, o in examples)
                          + "), so nothing was changed. Try --as 'what it should do', which starts without them")
        raise Failure(f"none of {len(drafts)} drafts worked on {brief(text)}. {LIMITS} If this needs none of these, "
                      "try --as 'what it should do' 'a typical input'")
    outs = [o for o in best.out.values() if o is not None]
    return {"name": name, "does": does, "examples": examples, "code": best.code, "votes": votes, "drafts": len(drafts),
            "trusted": votes >= need, "random": best.random, "same": bool(text) and len(outs) > 2 and len(set(outs)) == 1, "samples": [[t, best.out[t]] for t in samples if t != text and best.out[t]][:2],
            "model": MODEL}, drafts


# ---- storage and command line

def path(name):
    return os.path.join(HOME, name + ".json")


def load(name):
    try:
        with open(path(name), encoding="utf-8") as fh:
            cmd = json.load(fh)
        return {k: cmd[k] for k in ("name", "does", "examples", "code", "trusted")}
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        raise Failure(f"{path(name)} is damaged; remove it with --forget")


def save(cmd):
    os.makedirs(HOME, exist_ok=True)
    tmp = f"{path(cmd['name'])}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cmd, fh, indent=1)
    os.replace(tmp, path(cmd["name"]))


def safe(s):
    """Generated output may colour text but must not drive the terminal in any other way. All ordinary text passes unchanged."""
    s = re.sub("(\x1b\\[[0-9;]*m)|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]|\r(?!\n)", lambda m: m[1] or "\N{REPLACEMENT CHARACTER}", s)
    return s + "\x1b[0m" if "\x1b" in s else s


def brief(s):
    """On one line and in quotes, so that spaces, line breaks and invisible characters can be seen."""
    s = "".join(ch if ch.isprintable() else repr(ch)[1:-1] for ch in json.dumps(s, ensure_ascii=False))
    return s if len(s) <= 100 else s[:96] + '..."'


def typed(prompt):
    """A line from the person, even while stdin is piped text. None if they only press Enter."""
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        with open("/dev/tty", encoding="utf-8", errors="replace") as tty:
            if tty.isatty():
                termios.tcflush(tty, termios.TCIFLUSH)      # keys pressed before the question are not an answer
            return tty.readline().strip() or None
    except OSError:
        return None


def ask_meaning(name, guess):
    answer = typed(safe(f"{name} is new. My guess: {guess}\n  Press Enter if that is right, or say what it should do: "))
    if (answer or "").lower().strip(".!") in ("n", "no", "nope", "wrong"):
        answer = typed("  Then what should it do? ")
    return None if (answer or "").lower().strip(".!") in ("y", "yes", "yep", "ok", "right", "correct") else answer


def ask_person(text, rivals):
    """One question beats many guesses. Returns the exact output wanted, or None to skip."""
    print(f"  The drafts disagree. For the input {brief(text)}, which output is right?", file=sys.stderr)
    labels = "123456789" if any(len(o) == 1 and o.isalpha() for o in rivals) else "abcdefgh"
    options = dict(zip([ch for ch in labels if ch not in [o.lower() for o in rivals]], rivals))
    for letter, o in options.items():
        cut = max(0, max(len(os.path.commonprefix([o, p])) for p in rivals if p != o) - 60)     # long: show where they differ
        print(f"    {letter}) {'...' if cut else ''}{brief(o[cut:])}", file=sys.stderr)
    answer = typed(f"  Type {', '.join(options)}, or the exact output you want in \"quotes\", or press Enter to skip: ")
    if answer and len(answer) > 1 and answer[0] == answer[-1] == '"':
        try:
            answer = json.loads(answer)         # quoted: taken literally, and may contain \n
        except ValueError:
            answer = answer[1:-1]
    else:
        answer = answer and options.get(answer.rstrip(")"), answer)         # "a" picks a line
    if answer is not None:
        print(f"  Noted: {brief(text)} must give {brief(answer)}", file=sys.stderr)
    return answer


def main(argv):
    say = lambda s: print(safe(s), file=sys.stderr, flush=True)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "--list":
        for f in sorted(os.listdir(HOME)) if os.path.isdir(HOME) else []:
            if f.endswith(".json") and NAME.fullmatch(f[:-5]):
                try:
                    c = load(f[:-5])
                    print(safe(f"{c['name']:<20} {'' if c['trusted'] else '(unsure) '}{c['does']}"))
                except Failure as e:
                    print(safe(str(e)))
        return 0
    name, rest = argv[0], argv[1:]
    if not NAME.fullmatch(name):
        raise Failure("a command name is lower-case letters, digits and dashes, such as word-count")
    flag = rest[0] if rest and re.fullmatch("--[a-z]+", rest[0]) else ""
    if flag and flag not in OPTIONS or OPTIONS & set(rest[1:]):
        raise Failure("options (--as, --teach, --show, --forget) go right after the command name")
    if flag == "--forget":
        try:
            os.remove(path(name))
            return 0
        except FileNotFoundError:
            raise Failure(f"{name} has not been conjured yet")
    cmd = load(name)
    if flag == "--show":
        if not cmd:
            raise Failure(f"{name} has not been conjured yet")
        print(safe(cmd["code"]), end="")
        return 0

    wish, examples, rewrite = cmd["does"] if cmd else "", cmd["examples"] if cmd else [], cmd is None
    if flag == "--teach":
        if len(rest) != 3:
            raise Failure("use: --teach 'input' 'exact output'")
        text = rest[1]
        examples, rewrite = [e for e in examples if e[0] != text] + [[text, rest[2]]], True
    else:
        if flag == "--as":
            if len(rest) < 2:
                raise Failure("use: --as 'what it should do' 'some text'")
            wish, rest, examples, rewrite = rest[1], rest[2:], [], True
        text = " ".join(rest) if rest or sys.stdin.isatty() else sys.stdin.read().removesuffix("\n")
        if rest and os.path.isfile(text):
            raise Failure(f"that is a file. To use what is in it, end the line with: < {shlex.quote(text)}   To use its name, pipe the name in")
        if flag == "--as" and not text:
            text = None
    if rewrite:
        person = sys.stderr.isatty()
        if person and rest and not sys.stdin.isatty() and os.fstat(0).st_size:
            say("  note: a command takes one text, the words you typed; the piped text is not used")
        cmd, _ = conjure(name, text, wish, examples, say, ask_person if person else None, ask_meaning if person else None)
        try:
            save(cmd)
        except OSError as e:
            say(f"  could not be kept: {e}")
        for i, o in cmd["samples"]:
            say(f"  e.g. {brief(i)} gives {brief(o)}")
        if cmd["random"]:
            say("  its output changes every time, so the drafts could not be compared: check that it looks right\n")
        elif cmd["trusted"]:
            say(f"  {cmd['votes']} of {cmd['drafts']} drafts agree{', but gave this for every input they were tried on' if cmd['same'] else ''}\n")
        else:
            say(f"  the {cmd['drafts']} drafts did not agree, so this may be wrong{' on other inputs' if cmd['examples'] else ''}. {LIMITS}\n"
                "  Correct it with --teach 'input' 'output', or describe it with --as\n")
        if text is None:
            return 0
    elif not cmd["trusted"]:
        say(f"note: the drafts of {name} disagreed, so this may be wrong")
    result = run_boxed(cmd["code"], [text])[0]
    if "out" not in result:
        raise Failure(f"{name} failed on this input: {result['error']}")
    print(safe(result["out"].removesuffix("\n")), flush=True)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding="utf-8-sig" if stream is sys.stdin else "utf-8", errors="replace")
    try:
        sys.exit(main(sys.argv[1:]))
    except Failure as e:
        sys.exit(safe(f"conjure: {e}"))
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:                     # the next program in the pipe has seen enough
        os._exit(0)
