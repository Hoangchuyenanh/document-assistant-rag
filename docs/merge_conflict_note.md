# Merge conflict practice note

**Purpose.** Goal 3 practice: create a deliberate merge conflict, resolve it, and explain the
decision. The conflict was set up on purpose on 2026-12-17. It is a practice exercise, not a
conflict that came from teamwork.

## Setup

Two branches changed the same line of `README.md` (line 64, the "Quick start" requirements
line) in different ways, starting from the same commit `eee3b94`:

| Branch | Commit | Change to line 64 |
|---|---|---|
| `main` | `6b0312d` docs: state which Python versions CI tests | Added "(CI tests 3.12 and 3.13)" |
| `practice/merge-conflict` | `df3ff54` docs: explain when Docker is needed | Added "it is only needed to build the container image" |

## What Git reported

```text
$ git switch main
$ git merge practice/merge-conflict
Auto-merging README.md
CONFLICT (content): Merge conflict in README.md
Automatic merge failed; fix conflicts and then commit the result.

$ git status --short
UU README.md
```

The conflicted region in `README.md`:

```text
<<<<<<< HEAD
Requires **Python 3.12+** (CI tests 3.12 and 3.13) and Git. Docker is optional.
=======
Requires **Python 3.12+** and Git. Docker is optional: it is only needed to build the container image.
>>>>>>> practice/merge-conflict
```

`HEAD` is the version on `main` (the branch being merged *into*). The part below `=======`
is the incoming version from `practice/merge-conflict`.

## Resolution and reasoning

Neither side was wrong. Each added a *different, compatible* fact: which Python versions CI
tests, and when Docker is actually needed. Picking one side ("ours" or "theirs") would have
silently thrown away useful information, so I combined them:

```text
Requires **Python 3.12+** (CI tests 3.12 and 3.13) and Git. Docker is optional: it is only needed to build the container image.
```

Steps:

1. Edit `README.md`, replacing the whole block from `<<<<<<<` to `>>>>>>>` with the combined
   line.
2. Check that no conflict markers remain: `grep -nE '^(<<<<<<<|=======|>>>>>>>)' README.md`
   prints nothing.
3. `git add README.md`, then `git commit --no-edit`, which creates merge commit `69da6b3`.

Resulting history:

```text
*   69da6b3 Merge branch 'practice/merge-conflict'
|\
| * df3ff54 docs: explain when Docker is needed (practice branch)
* | 6b0312d docs: state which Python versions CI tests
|/
* eee3b94 Initial commit: grounded document assistant with tests, CI, eval and docs
```

## What I learned

- A conflict means two changes touched the *same lines*. It does not by itself mean that
  either change is wrong. Read both sides before choosing.
- When the changes are compatible, combine them. When they contradict each other, check with
  the other author (or the issue or PR discussion) instead of guessing.
- Always search for leftover markers and re-run the checks (`ruff`, `pytest`) after resolving.
  CI on the merged `main` then confirms nothing else broke.
- Keeping branches small and short-lived makes conflicts rarer and easier to resolve.
