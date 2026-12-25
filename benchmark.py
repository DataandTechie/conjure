"""How often does conjure write a correct command?

    python3 benchmark.py              both scored sets (about 6 minutes)
    python3 benchmark.py described    24 commands, each with a one-line description of what it should do
    python3 benchmark.py names        18 commands given by name only, accepting the LLM's guess at the meaning
    python3 benchmark.py practice     the 24 tasks that were studied while improving the tool

A command is right if it gives the right output for every hidden check and for the input it was created with. The LLM
never sees a hidden answer. Each task is scored three ways that share the drafts written before the first answer: the
first draft alone, the tool working alone, and the tool with a person answering its questions. That person is simulated
by a reference solution. They never slip and can answer even odd inputs, so a real person would probably help less. They
skip a question about a hidden check. Seconds are the LLM's time only.

With so few tasks, luck alone often moves a score by 10 points and sometimes by 20; "range" is the 95% interval for that.
The tasks are textbook ones, and one (kebab) is a close cousin of a practice task. Everyday requests may go differently.
"""
import calendar
import codecs
import datetime
import json
import math
import re
import statistics
import sys
import time

import conjure as c

MORSE = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", (
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- -.-- --.. "
    "----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----.").split()))
SCRABBLE = {ch: n for n, chars in {1: "aeioulnstr", 2: "dg", 3: "bcmp", 4: "fhvwy", 5: "k", 8: "jx", 10: "qz"}.items() for ch in chars}


def roman(t):
    n, out = int(t), ""
    for v, s in zip((1000, 900, 500, 400, 100, 90, 50, 40, 10, 9, 5, 4, 1), "M CM D CD C XC L XL X IX V IV I".split()):
        out, n = out + s * (n // v), n % v
    return out


def factors(t):
    n, p, out = int(t), 2, []
    while n > 1:
        while n % p == 0:
            out.append(str(p))
            n //= p
        p += 1
    return " ".join(out)


def collatz(t):
    n, k = int(t), 0
    if n < 1:
        raise ValueError("never reaches 1")
    while n != 1:
        n, k = (n // 2 if n % 2 == 0 else 3 * n + 1), k + 1
    return k


def fib(t):
    a, b = 0, 1
    for _ in range(int(t)):
        a, b = b, a + b
    return a


def yes(b):
    return "yes" if b else "no"


def letters(t, f):
    return "".join(chr((97 if ch.islower() else 65) + f(ord(ch.lower()) - 97)) if ch.isascii() and ch.isalpha() else ch for ch in t)


def day(s):
    return datetime.date.fromisoformat(s)


# name, what it should do, first input, reference solution, hidden checks (typed by hand, compared with the reference below)
PRACTICE = [
    ("vowels", "count the vowels (a e i o u) in the text", "hello world", lambda t: sum(ch in "aeiou" for ch in t.lower()),
     {"Education": "5", "rhythm": "0", "AEIOU xyz": "5", "a": "1"}),
    ("roman", "convert a whole number to Roman numerals", "1994", roman, {"4": "IV", "2026": "MMXXVI", "3999": "MMMCMXCIX", "40": "XL"}),
    ("unroman", "convert Roman numerals to a whole number", "MCMXCIV", lambda t: next(n for n in range(1, 4000) if roman(n) == t),
     {"IV": "4", "MMXXVI": "2026", "XC": "90", "III": "3"}),
    ("morse", "convert text to Morse code using . and -, with one space between letters and ' / ' between words", "sos",
     lambda t: " / ".join(" ".join(MORSE[ch] for ch in w) for w in t.upper().split()),
     {"hi": ".... ..", "Hello": ".... . .-.. .-.. ---", "a b": ".- / -...", "42": "....- ..---"}),
    ("rot13", "apply the ROT13 cipher to the letters, keep everything else and the case", "Hello", lambda t: codecs.encode(t, "rot13"),
     {"uryyb": "hello", "Zebra 9!": "Mroen 9!", "a-z": "n-m"}),
    ("reverse-words", "reverse the order of the words", "one two three", lambda t: " ".join(t.split()[::-1]),
     {"a b": "b a", "single": "single", "to be or not": "not or be to"}),
    ("palindrome", "print yes if the text is a palindrome ignoring case, spaces and punctuation, otherwise no", "racecar",
     lambda t: yes((s := re.sub(r"\W", "", t.lower())) == s[::-1]),
     {"A man, a plan, a canal: Panama": "yes", "hello": "no", "No lemon, no melon": "yes", "ab": "no"}),
    ("leap", "print yes if the year is a leap year, otherwise no", "2024", lambda t: yes(int(t) % 4 == 0 and (int(t) % 100 or int(t) % 400 == 0)),
     {"1900": "no", "2000": "yes", "2023": "no", "2400": "yes"}),
    ("binary", "convert a whole number to binary digits without any prefix", "10", lambda t: format(int(t), "b"),
     {"0": "0", "255": "11111111", "1": "1", "1024": "10000000000"}),
    ("title-snake", "convert a phrase to snake_case in lower case", "Hello World", lambda t: "_".join(t.lower().split()),
     {"My Big File": "my_big_file", "one": "one", "Total Cost Today": "total_cost_today"}),
    ("camel", "convert snake_case to camelCase", "hello_world", lambda t: re.sub(r"_(.)", lambda m: m[1].upper(), t),
     {"my_big_file": "myBigFile", "one": "one", "a_b_c": "aBC"}),
    ("sum-numbers", "add up all whole numbers found in the text", "I have 2 cats and 3 dogs", lambda t: sum(map(int, re.findall(r"\d+", t))),
     {"10 20 30": "60", "a1b22": "23", "none": "0", "7": "7"}),
    ("longest-word", "print the longest word, the first one if there is a tie", "the quick brown fox", lambda t: max(t.split(), key=len),
     {"a bbb cc": "bbb", "one two six": "one", "hi there you": "there"}),
    ("initials", "print the upper-case first letter of each word joined with no separator", "john smith",
     lambda t: "".join(w[0].upper() for w in t.split()), {"ada king lovelace": "AKL", "bob": "B", "north east west": "NEW"}),
    ("fizzbuzz", "for a whole number print FizzBuzz if divisible by 15, Fizz if by 3, Buzz if by 5, otherwise the number", "15",
     lambda t: ("Fizz" * (int(t) % 3 == 0) + "Buzz" * (int(t) % 5 == 0)) or int(t), {"9": "Fizz", "10": "Buzz", "30": "FizzBuzz", "7": "7"}),
    ("prime-factors", "print the prime factors in increasing order with repeats, separated by single spaces", "12", factors,
     {"7": "7", "100": "2 2 5 5", "97": "97", "360": "2 2 2 3 3 5"}),
    ("c2f", "convert degrees Celsius to Fahrenheit, rounded to one decimal place, number only", "25", lambda t: f"{float(t) * 9 / 5 + 32:.1f}",
     {"0": "32.0", "100": "212.0", "-40": "-40.0", "36.6": "97.9"}),
    ("duration", "convert a number of seconds to H:MM:SS", "3661", lambda t: f"{int(t) // 3600}:{int(t) // 60 % 60:02}:{int(t) % 60:02}",
     {"59": "0:00:59", "3600": "1:00:00", "86399": "23:59:59", "0": "0:00:00"}),
    ("rle", "run-length encode the text as each character followed by its count", "aaabb",
     lambda t: re.sub(r"(.)\1*", lambda m: m[1] + str(len(m[0])), t), {"abc": "a1b1c1", "zzzz": "z4", "aabaa": "a2b1a2"}),
    ("weekday", "print the English weekday name of a date given as YYYY-MM-DD", "2024-01-01", lambda t: day(t).strftime("%A"),
     {"2000-01-01": "Saturday", "2026-12-24": "Thursday", "1969-07-20": "Sunday"}),
    ("acronym-dots", "print the first letter of each word in upper case, each followed by a dot, with no spaces", "united states",
     lambda t: "".join(w[0].upper() + "." for w in t.split()), {"as soon as possible": "A.S.A.P.", "hi": "H.", "for your information": "F.Y.I."}),
    ("luhn", "print valid if the digits pass the Luhn checksum, otherwise invalid", "79927398713",
     lambda t: "valid" if sum(sum(divmod(int(ch) * (1 + i % 2), 10)) for i, ch in enumerate(reversed(t))) % 10 == 0 else "invalid",
     {"79927398710": "invalid", "18": "valid", "19": "invalid", "0": "valid"}),
    ("pig-latin", "convert each lower-case word to pig latin: if it starts with a vowel add way, otherwise move all leading consonants to the end and add ay",
     "hello world", lambda t: " ".join(w + "way" if w[0] in "aeiou" else re.sub(r"^([^aeiou]+)(.*)", r"\2\1ay", w) for w in t.split()),
     {"apple": "appleway", "string": "ingstray", "pig latin": "igpay atinlay"}),
    ("calc", "evaluate an arithmetic expression with + - * and parentheses on whole numbers", "2+3*4",
     lambda t: eval(t, {"__builtins__": {}}) if re.fullmatch(r"[\d+\-*() ]+", t) else 1 / 0,
     {"(2+3)*4": "20", "10-4-3": "3", "2*(3+(4-1))": "12", "7": "7"}),
]

SCORED = [
    ("consonants", "count the consonants (letters other than a e i o u) in the text", "hello", lambda t: sum(ch.isalpha() and ch not in "aeiou" for ch in t.lower()),
     {"Education": "4", "aeiou": "0", "Big Cat 9!": "4", "xyz": "3"}),
    ("swap-case", "swap upper and lower case of every letter", "Hello World", str.swapcase, {"abc": "ABC", "PyThOn 3": "pYtHoN 3", "Z": "z"}),
    ("hex", "convert a whole number to lower-case hexadecimal without any prefix", "255", lambda t: format(int(t), "x"),
     {"0": "0", "16": "10", "3735928559": "deadbeef", "10": "a"}),
    ("unhex", "convert a hexadecimal number to a decimal whole number", "ff", lambda t: int(t, 16), {"10": "16", "DEADBEEF": "3735928559", "a": "10", "0": "0"}),
    ("kebab", "convert a phrase to kebab-case in lower case", "Hello World", lambda t: "-".join(t.lower().split()),
     {"My Big File": "my-big-file", "one": "one", "Total Cost Today": "total-cost-today"}),
    ("snake", "convert camelCase to snake_case", "helloWorld", lambda t: re.sub(r"(?<!^)([A-Z])", r"_\1", t).lower(),
     {"myBigFile": "my_big_file", "one": "one", "getUserName": "get_user_name"}),
    ("digit-sum", "add up the individual digits of a whole number", "1234", lambda t: sum(int(ch) for ch in t if ch.isdigit()), {"0": "0", "999": "27", "1000001": "2", "58": "13"}),
    ("factorial", "print the factorial of a whole number", "5", lambda t: math.factorial(int(t)), {"0": "1", "1": "1", "10": "3628800", "20": "2432902008176640000"}),
    ("collatz", "print how many Collatz steps (halve if even, otherwise triple and add one) the number needs to reach 1", "6", collatz,
     {"1": "0", "2": "1", "27": "111", "7": "16"}),
    ("gcd", "print the greatest common divisor of two whole numbers separated by a space", "12 18", lambda t: math.gcd(*map(int, t.split())),
     {"7 13": "1", "100 75": "25", "0 5": "5", "270 192": "6"}),
    ("shift3", "shift every letter forward by 3 in the alphabet, wrapping around, keeping case and other characters", "xyz", lambda t: letters(t, lambda i: (i + 3) % 26),
     {"abc": "def", "Hello, World!": "Khoor, Zruog!", "XYZ 1": "ABC 1"}),
    ("atbash", "apply the Atbash cipher (a becomes z, b becomes y and so on), keeping case and other characters", "abc", lambda t: letters(t, lambda i: 25 - i),
     {"zyx": "abc", "Hello 1!": "Svool 1!", "M": "N"}),
    ("dedupe", "remove repeated words, keeping the first of each in the original order, separated by single spaces", "a b a c b", lambda t: " ".join(dict.fromkeys(t.split())),
     {"Paris London Paris": "Paris London", "one": "one", "z y z y x": "z y x"}),
    ("sort-words", "sort the words alphabetically, separated by single spaces", "pear apple fig", lambda t: " ".join(sorted(t.split(), key=str.lower)),
     {"Bob Alice Bob": "Alice Bob Bob", "one": "one", "delta alpha charlie bravo": "alpha bravo charlie delta"}),
    ("anagram", "print yes if the two words separated by a space are anagrams ignoring case, otherwise no", "listen silent",
     lambda t: (lambda a, b: yes(sorted(a) == sorted(b)))(*t.lower().split()), {"Dusty study": "yes", "abc abd": "no", "aab abb": "no", "tea eat": "yes"}),
    ("f2c", "convert degrees Fahrenheit to Celsius, rounded to one decimal place, number only", "212", lambda t: f"{(float(t) - 32) * 5 / 9:.1f}",
     {"32": "0.0", "-40": "-40.0", "98.6": "37.0", "100": "37.8"}),
    ("minutes", "convert a time given as H:MM to the total number of minutes", "2:30", lambda t: int(t.split(":")[0]) * 60 + int(t.split(":")[1]),
     {"0:05": "5", "10:00": "600", "23:59": "1439"}),
    ("ordinal", "add the English ordinal suffix to a whole number, such as 1st or 4th", "1",
     lambda t: t + ("th" if int(t) % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(int(t) % 10, "th")), {"11": "11th", "13": "13th", "20": "20th", "22": "22nd", "112": "112th", "103": "103rd"}),
    ("commas", "format a whole number with commas as thousands separators", "1234567", lambda t: f"{int(t):,}", {"999": "999", "1000": "1,000", "12345678901": "12,345,678,901"}),
    ("is-prime", "print yes if the number is prime, otherwise no", "7", lambda t: yes(int(t) > 1 and all(int(t) % i for i in range(2, math.isqrt(int(t)) + 1))),
     {"0": "no", "1": "no", "2": "yes", "4": "no", "91": "no", "289": "no", "7919": "yes"}),
    ("fib", "print the nth Fibonacci number, where the 1st and the 2nd are both 1", "10", fib, {"3": "2", "50": "12586269025", "100": "354224848179261915075"}),
    ("unrle", "expand run-length encoding where each character is followed by its count", "a3b2", lambda t: "".join(ch * int(n) for ch, n in re.findall(r"(\D)(\d+)", t)),
     {"x1": "x", "a2b1a2": "aabaa", "z10": "zzzzzzzzzz"}),
    ("days-between", "print the number of days between two dates given as YYYY-MM-DD separated by a space", "2024-01-01 2024-03-01",
     lambda t: abs(day(t.split()[1]) - day(t.split()[0])).days, {"2023-01-01 2024-01-01": "365", "2026-12-24 2026-12-25": "1", "2000-01-01 2000-01-01": "0", "2023-09-01 2023-07-01": "62"}),
    ("scrabble", "print the English Scrabble score of a word, ignoring case", "cabbage", lambda t: sum(SCRABBLE.get(ch, 0) for ch in t.lower()),
     {"Quiz": "22", "a": "1", "jukebox": "27", "abcdefghijklmnopqrstuvwxyz": "87"}),
]

# Names that say it all. No format was asked for, so answers are judged the way a person would (see acceptable).
NAMES = [
    ("circle-area", "", "5", lambda t: math.pi * float(t) ** 2, {"1": "3.1416", "10": "314.159", "2.5": "19.635"}),
    ("reverse-text", "", "hello", lambda t: t[::-1], {"abc": "cba", "a b": "b a", "Racecar": "racecaR", "Hi, Bob!": "!boB ,iH"}),
    ("word-count", "", "the quick brown fox", lambda t: len(t.split()), {"one": "1", "a b c d e": "5", "to be or not to be": "6", "don't  stop": "2"}),
    ("binary-to-decimal", "", "1010", lambda t: int(t, 2), {"1": "1", "11111111": "255", "0": "0"}),
    ("hypotenuse", "", "3 4", lambda t: math.hypot(*map(float, t.split())), {"5 12": "13", "1 1": "1.4142", "1.5 2": "2.5"}),
    ("remove-vowels", "", "hello world", lambda t: re.sub("[aeiouAEIOU]", "", t), {"Education": "dctn", "rhythm": "rhythm", "Big Cat 9!": "Bg Ct 9!"}),
    ("is-even", "", "4", lambda t: yes(int(t) % 2 == 0), {"7": "no", "0": "yes", "13": "no", "100": "yes"}),
    ("square-root", "", "16", lambda t: math.sqrt(float(t)), {"25": "5", "2.25": "1.5", "2": "1.4142"}),
    ("day-of-year", "", "2024-03-01", lambda t: day(t).timetuple().tm_yday, {"2023-12-31": "365", "2024-12-31": "366", "2023-01-01": "1"}),
    ("title-case", "", "hello world", lambda t: " ".join(w.capitalize() for w in t.split()), {"the big cat": "The Big Cat", "one": "One", "don't stop": "Don't Stop"}),
    ("km-to-miles", "", "10", lambda t: float(t) / 1.609344, {"100": "62.137", "5": "3.1069", "42.195": "26.219"}),
    ("remove-spaces", "", "hello big world", lambda t: "".join(t.split()), {"a b c": "abc", "one": "one", "x,  y!": "x,y!"}),
    ("last-word", "", "the quick brown fox", lambda t: t.split()[-1], {"one": "one", "to be or not": "not"}),
    ("max-number", "", "3 9 2", lambda t: max(t.split(), key=float), {"1 2 3": "3", "-5 -2": "-2", "7": "7", "10 9.5": "10"}),
    ("average", "", "2 4 6", lambda t: statistics.mean(map(float, t.split())), {"1 2": "1.5", "10": "10", "1.5 2.5 8": "4"}),
    ("ascii-code", "", "A", ord, {"a": "97", "Z": "90", "0": "48"}),
    ("days-in-month", "", "2024-02", lambda t: calendar.monthrange(*map(int, t.split("-")))[1], {"2023-02": "28", "1900-02": "28", "2024-04": "30", "2023-12": "31"}),
    ("first-letter", "", "hello", lambda t: t[0], {"world": "w", "Apple": "A", "xyz": "x"}),
]


def exact(got, want, given):
    return got.strip() == want


def acceptable(got, want, given):
    """Would a person call it right if they had not asked for a format? 'True' for yes, '10 km = 6.21 miles' for 6.2137."""
    got = got.strip()
    if want in ("yes", "no"):
        said = set(re.findall("[a-z]+", got.lower()))
        return ("no" if said & {"no", "not", "false", "odd"} else "yes" if said & {"yes", "true", "even"} else "") == want
    if re.fullmatch(r"-?[\d.]+", want):
        near = 1e-9 if float(want).is_integer() else 0.005 * abs(float(want))
        numbers = [re.findall(r"-?\d+(?:\.\d+)?", s.replace(",", "")) for s in (got, got.replace(given, " ", 1))]
        return any(len(n) == 1 and abs(float(n[0]) - float(want)) <= near for n in numbers)
    return want in (got, got.strip("'\""), re.split(": | is | = | -> ", got)[-1].strip("'\"."))


for _set, _judge in ((PRACTICE, exact), (SCORED, exact), (NAMES, acceptable)):
    for _name, _, _first, _ref, _checks in _set:
        for _i, _want in _checks.items():
            assert _judge(str(_ref(_i)), _want, _i), (_name, _i, _ref(_i), _want)
        _checks[_first] = str(_ref(_first))


def correct(code, checks, judge):
    res = c.run_boxed(code, list(checks))
    return all(judge(r.get("out", ""), want, i) for r, (i, want) in zip(res, checks.items()))


class Replay:
    """Remembers LLM replies so every way of using the tool starts from the same drafts, and adds up their real cost."""

    def __init__(self, ask):
        self.ask, self.seen, self.seconds, self.replies = ask, {}, 0.0, []

    def __call__(self, *args, **kw):
        key = json.dumps([args, kw], sort_keys=True, default=str)
        if key not in self.seen:
            t = time.monotonic()
            try:
                self.seen[key] = (self.ask(*args, **kw), time.monotonic() - t)
            except c.Failure as e:
                sys.exit(f"stopped, no result: {e}")    # an outage is not a wrong answer
        self.seconds += self.seen[key][1]
        self.replies.append(self.seen[key][0])
        return self.seen[key][0]


def attempt(task, replay, judge, person):
    name, wish, first, ref, checks = task
    asked = []

    def answer(text, rivals):
        asked.append([text, rivals, None])
        if text != first and text.split() in [i.split() for i in checks]:
            return None                     # a hidden check: the answer would reach the LLM
        try:
            right = str(ref(text))
        except Exception:
            return None                     # an input that makes no sense for this command
        asked[-1][2] = next((o for o in rivals if judge(o, right, text)), right)
        return asked[-1][2]

    replay.seconds, replay.replies = 0.0, []
    try:
        cmd, drafts = c.conjure(name, first, wish, **({"ask_user": answer} if person else {}))
        right, sure, code = correct(cmd["code"], checks, judge), cmd["trusted"] and not cmd["random"], cmd["code"]
    except c.Failure as e:                  # it gave up and said so
        right, sure, code, drafts, cmd = False, False, "", [], {"does": str(e)}
    return {"right": right, "sure": sure, "drafts": len(drafts), "seconds": round(replay.seconds, 1), "asked": asked, "does": cmd["does"], "code": code}


def run(tasks, judge):
    rows = []
    c.ask = replay = Replay(getattr(c.ask, "ask", c.ask))
    for task in tasks:
        alone = attempt(task, replay, judge, False)
        first = c.extract(replay.replies[1])            # the first reply was the plan
        rows.append({"name": task[0], "first_draft": {"right": correct(first, task[4], judge), "code": first},
                     "alone": alone, "with_person": attempt(task, replay, judge, True)})
        show = lambda r: ("right" if r["right"] else "WRONG") + ("" if r["sure"] else ", said unsure") + f", {r['seconds']:.0f} s"
        print(f"{task[0]:<18} first draft {'right' if rows[-1]['first_draft']['right'] else 'WRONG'} | alone {show(alone):<26}"
              f"| with person {show(rows[-1]['with_person'])}, {len(rows[-1]['with_person']['asked'])} questions", flush=True)

    def summary(key):
        rs, n = [r[key] for r in rows], len(rows)
        right = sum(r["right"] for r in rs)
        mid, half = (right + 1.92) / (n + 3.84), 1.96 * math.sqrt(right * (n - right) / n + 0.96) / (n + 3.84)        # Wilson
        out = {"right": f"{right} of {n}", "range": f"{100 * (mid - half):.0f} to {100 * (mid + half):.0f}%"}
        if key != "first_draft":
            sure = [r["right"] for r in rs if r["sure"]]
            out |= {"called_sure": len(sure), "right_when_sure": sum(sure), "questions": sum(len(r["asked"]) for r in rs),
                    "median_seconds": round(statistics.median(r["seconds"] for r in rs), 1)}
        return out
    result = {key: summary(key) for key in ("first_draft", "alone", "with_person")}
    print("\n".join(f"{key}: {value}" for key, value in result.items()) + "\n", flush=True)
    return {"summary": result, "tasks": rows}


def main(which="scored", out="benchmark.json"):
    sets = {"described": (SCORED, exact), "names": (NAMES, acceptable), "practice": (PRACTICE, exact)}
    chosen = ("described", "names") if which == "scored" else (which,)
    result = {"model": c.MODEL, **{k: run(*sets[k]) for k in chosen}}
    with open(out, "w") as fh:
        json.dump(result, fh, indent=1)


if __name__ == "__main__":
    main(*sys.argv[1:3])
