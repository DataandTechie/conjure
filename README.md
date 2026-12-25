# conjure

Conjure lets me create small command-line tools by describing what I want in plain English.

The language model runs locally through Ollama. It writes a few independent drafts, tests them in a locked-down macOS sandbox, asks a question when the drafts disagree, and saves the winning Python code. After that, running the command does not involve the model.

```text
$ python3 conjure.py vowel-count "programming language"
vowel-count is new. My guess: A vowel-count tool counts the number of vowels in a given string of text.
  Press Enter if that is right, or say what it should do:
  draft 1: works
  draft 2: works
  draft 3: works
  3 of 3 drafts agree

7
```

The first run took 3.6 seconds; the cached run took 0.1 seconds.

## Why the sandbox matters

Generated code is still a guess. The sandbox prevents it from reading files, writing files, starting programs, using the network or inspecting other processes. It is stopped after 5 seconds of CPU time or 400 MB of memory.

The model can still make the same mistake three times, so this is not a replacement for checking an important result.

## Install and use

Install Ollama with the `llama3.2` model, then run:

```bash
python3 conjure.py NAME some text
python3 conjure.py NAME --as 'what it should do'
python3 conjure.py NAME --teach 'input' 'expected output'
python3 conjure.py NAME --show
python3 conjure.py --list
```

Commands are saved in a `conjured` folder beside the script. There is no network access, file access or add-on package support for generated commands.

## Early benchmark

On 24 practice tasks, the first draft was right 17 times, Conjure alone was right 18 times, and Conjure after answering its questions was right 21 times. I studied those tasks while improving the tool, so they are not a fair final evaluation. The separate 42-task benchmark is included:

```bash
python3 benchmark.py
```

Run the tests with:

```bash
python3 -m unittest
```

This is a small experiment in making local LLM-generated code earn its way into a reusable command.
