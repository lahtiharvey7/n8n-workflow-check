# n8n workflow check

Finds n8n workflow files that look fine but can't work, and stops a commit from quietly breaking the good ones.

An AI node can turn into a "No Operation" node, or a connection can point at a node that no longer exists, and the file still looks fine. n8n 2 refuses to import some of these. n8n 1 imports them all, then crashes, or reports success after skipping half the work. A lost AI node goes unnoticed in both. This reads the exported file and tells you first.

```
$ n8n-workflow-check examples/damaged.json
examples/damaged.json
  error   placeholder-node [Summarize]: No-Op node still has settings (promptType, text): its real type was lost
  error   missing-reference [Summarize]: reads 'Get orders', which is not in the workflow
  error   missing-source [Get orders]: has connections but is not in the workflow, so 'Summarize' no longer gets its input
  error   missing-target [Every morning]: connects to 'Get orders', which is not in the workflow

1 workflow file checked, 1 with errors
```

It needs Python 3.10 or later and nothing else. It only reads files: it never runs a workflow, contacts n8n or sends anything anywhere.

## Why it exists

A popular collection of n8n workflows was [damaged by two bulk commits](https://github.com/Zie619/n8n-workflows/issues/200) in September 2025. AI nodes lost their types, connections pointed nowhere, and the damage was still there more than a year later.

Replaying the worst of those commits with `--since` flags 2,045 of the 2,057 workflows it changed, in about 10 seconds. As of December 2026, n8n 2 refuses to import 1,364 of the 2,061 files in that collection.

## Use it on pull requests

```yaml
# .github/workflows/n8n.yml
name: n8n workflows
on: [pull_request]
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
      - uses: lahtiharvey7/n8n-workflow-check@d52b9725627066e36e5973f97feb7c999a12856a  # v0.1.2
        with:
          paths: workflows
```

Problems appear as annotations on the changed files. It compares with the pull request's base, so **problems you already had don't fail the build**. Only new ones do.

| Input | Default | |
| --- | --- | --- |
| `paths` | `.` | Files or folders, one per line |
| `since` | the pull request's base, or the previous push | A commit to compare with, or `none` to check every file in full |
| `args` | | Extra options, one per line, such as `--strict` |

## Use it on your computer

```
pipx install git+https://github.com/lahtiharvey7/n8n-workflow-check

n8n-workflow-check workflows/                      # everything
n8n-workflow-check workflows/ --since origin/main  # only what your branch broke
n8n-workflow-check workflows/ --strict             # warnings fail too
n8n-workflow-check workflows/ --ignore credential-id
```

You can also copy `n8n_workflow_check.py` into your project. It is a single file.

As a [pre-commit](https://pre-commit.com) hook:

```yaml
repos:
  - repo: https://github.com/lahtiharvey7/n8n-workflow-check
    rev: d52b9725627066e36e5973f97feb7c999a12856a  # v0.1.2
    hooks:
      - id: n8n-workflow-check
```

## What it checks

**Errors**: the workflow can't do what it was built to do, or it leaks a key.

| Rule | |
| --- | --- |
| `unreadable` | The file isn't valid JSON, or has text after the workflow |
| `placeholder-node` | A No-Op node still carries another node's settings or an AI connection |
| `missing-target` | A connection points at a node that isn't in the workflow |
| `missing-source` | Connections are listed for a node that isn't in the workflow, often a renamed trigger |
| `missing-reference` | An expression or Code node reads a node that isn't in the workflow. A warning if the node never runs or a `try` block guards it |
| `duplicate-name`, `duplicate-id` | Two nodes share a name or an ID. n8n 1 runs only one of two nodes with the same name |
| `malformed` | A node or connection lacks something n8n requires, such as a type or position |
| `secret` | Text that looks like a live OpenAI, Anthropic, Stripe, GitHub, Slack, Google, AWS, Telegram or Airtable key. The key is never printed |
| `type-lost` | With `--since`: a working node became a No-Op |
| `connections-lost` | With `--since`: every connection between the remaining nodes is gone |

**Warnings**: worth cleaning before you share the file.

| Rule | |
| --- | --- |
| `pinned-data` | Saved test data is included, often real customer records |
| `credential-id` | A credential ID from your own n8n. It isn't a password, but it means nothing to anyone else |
| `resource-id` | A specific Google Sheet, Doc or Airtable base |
| `settings-lost` | With `--since`: a node that had settings now has none |

Exit code: `0` no errors, `1` errors found, `2` nothing could be checked. Use `--format json` for other tools.

## How it's tested

- **By running n8n.** [22 small workflows](tests/compare_with_n8n.py) are imported and run in n8n, and the checker's verdict has to match what happened. It does on n8n 1.123 and 2.50, and the test repeats with the latest n8n on every change here.
- **Against n8n's own import rules.** n8n 2 checks a workflow's structure when it imports it. On 45,704 public workflow files, and 5,924 deliberately corrupted ones, the two agreed every time on what gets refused.
- **Against a JavaScript parser.** It read 141,644 expressions and scripts from those files the same way, except for 3 that have no closing braces.

Version 0.1.0 had not been through these. It mistook some ordinary words for API keys and missed some of n8n's rules. Version 0.1.1 fixed that, but it missed two kinds of damage with `--since`, so use 0.1.2 or later.

## What it doesn't do

- It doesn't know every n8n node, so it can't tell you a setting is wrong or a node is outdated.
- It can't tell whether a workflow does the right thing. Run it in n8n for that.
- Secret detection covers common key formats only. A clean result is not proof that a file holds no secrets.
- A Code node that builds a node name while running can't be followed.

Other tools cover other ground: [valn8n](https://pypi.org/project/valn8n/) checks parameters and expression syntax, and [n8nwf-lint](https://github.com/Miss567/n8nwf-lint) looks for missing retries and error handling.

## Found a false alarm?

Please [open an issue](https://github.com/lahtiharvey7/n8n-workflow-check/issues) with the smallest workflow that shows it. Remove credentials and pinned data first.

To run the tests: `python -m unittest discover -s tests`.

## License

[MIT](LICENSE). Not affiliated with n8n.
