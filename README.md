# conjure

Type a command that does not exist. The LLM on your own computer writes it, tests it in a locked box, and keeps it.

    $ python3 conjure.py vowel-count "programming language"
    vowel-count is new. My guess: A vowel-count tool counts the number of vowels in a given string of text.
      Press Enter if that is right, or say what it should do:
      draft 1: works
      draft 2: works
      draft 3: works
      e.g. "hello world" gives "3"
      e.g. "python programming" gives "4"
      3 of 3 drafts agree

    7

    $ python3 conjure.py vowel-count rhythm
    0

The first run took 3.6 seconds, the second 0.1.

Free, fully local, one Python file, nothing to install beyond [Ollama](https://ollama.com) with `llama3.2`. Mac only,
because the locked box is a macOS feature.

## Why it does not just trust the LLM

Code from a small LLM is a guess, so conjure treats it as one:

1. It tells you what it thinks the command means. You press Enter or say it better.
2. It has the command written several times, separately.
3. Each draft runs in the box on your input, on sample inputs, and on variations of your input that tend to break bad code.
4. If three drafts behave alike, that behaviour wins. If they don't, it finds an input where they differ and asks you which
   output is right. One answer often settles it, and it becomes a permanent test for that command.
5. The winner is saved as plain Python. From then on no LLM is involved.

The box is there because nobody has read that code. Code in it cannot read your files, write anything, start programs, use
the network, or look at your other programs. It is stopped after 5 seconds of computing or 400 MB of memory.

## Commands

    python3 conjure.py NAME some text              use it, or create it on first use
    python3 conjure.py NAME < file.txt             give it text from a file; commands also chain with |
    python3 conjure.py NAME --as 'what it does'    describe it yourself (starts it afresh)
    python3 conjure.py NAME --teach 'in' 'out'     correct it with an example
    python3 conjure.py NAME --show                 read its code
    python3 conjure.py NAME --forget               delete it
    python3 conjure.py --list                      everything so far

## How often is it right?

On 24 practice tasks, each with a one-line description (median 5 seconds of LLM time):

| | right | 95% range |
|---|---|---|
| the LLM's first draft | 17 of 24 | 51 to 85% |
| conjure on its own | 18 of 24 | 55 to 88% |
| conjure, with its questions answered | 21 of 24 | 69 to 96% |

Read these with care. I studied these tasks while improving the tool, so they flatter it. They were measured shortly before
the last small fixes. The person answering was simulated and never makes mistakes. When working alone it called 22 results
sure, and 4 of those were wrong.

**The fair test has not been run yet**: 42 tasks kept apart for this, 18 of them given by name only. It takes about 6 minutes:

    python3 benchmark.py

## Limits

- The LLM is small. Three drafts can share the same mistake, so check a result that matters.
- A name alone is often too vague. Describing the command with `--as` works better.
- `--teach` never accepts code that fails your example, but often no draft passes and nothing changes.
- One text in, one text out. No files, network or add-on packages.

## Files

- `conjure.py`: the tool. Created commands go to a `conjured` folder beside it.
- `test_conjure.py`: 48 tests; run `python3 -m unittest`. The LLM is replaced by a script there. The box is not: hostile code really
  runs and is checked from outside.
- `benchmark.py`: the measurements above.
