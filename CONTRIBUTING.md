# Contributing to un-subscribird

Thanks for helping! Bug reports, ideas, docs fixes and code are all welcome. If you're new, look for issues
labelled [`good first issue`](https://github.com/jbuck2005/unsubscribird/labels/good%20first%20issue).

## Before you start

- **Something bigger than a small fix?** Open an issue first, so we can agree on the approach before you
  spend time on it.
- **A security problem, or personal data in the repo?** Don't open an issue. See [SECURITY.md](SECURITY.md).

## Privacy comes first

The images, clips and labels this project handles come from real households. So:

- **Use made-up data** in tests, docs, issues and pull requests. Never paste real camera serials, clip ids,
  IP addresses, hostnames, emails, tokens, or API responses copied from a real account. A clip id alone can
  identify an account.
- **Redact logs** before you share them.
- **Nothing home-specific** goes in the repo: no IPs, hostnames, paths, names or credentials.
  `tests/test_public_release.py` checks for common leaks. To add your own words to the check, set
  `UNSUB_PRIVATE_WORDS="word|other word"` when you run the tests.
- **No third-party calls from the pages**: no font or script CDNs. Self-host assets.
- Never log passwords, tokens or MQTT credentials, at any log level.

## Branches

- `main` holds releases, and `edge` is where work lands. **Open your pull request against `edge`.** GitHub
  offers `main` by default, so change the base when you open it.
- Name your branch `dev/<topic>`, for example `dev/fix-gallery-sort`.

## Running the tests

With Python 3.12 and ffmpeg installed:

```sh
pip install -r app/requirements.txt pytest httpx
pytest -q
```

The ML packages are large, and the tests don't need them because they use a fake embedder:

```sh
grep -vE '^(torch|torchvision|open_clip_torch|transformers)==' app/requirements.txt > /tmp/req-noml.txt
pip install -r /tmp/req-noml.txt pytest httpx
```

You can also use Docker. See [Tests](README.md#tests) in the README. CI also runs
`ruff check --select E9,F app tests deploy`.

## Pull requests

- Keep each pull request to one change, and add or update tests for it.
- Don't bump the version. Releases do that.
- Fill in the checklist in the pull request template.
- **How it gets merged.** The deploy pipeline only takes commits from the maintainer, so your pull request is
  merged as a single commit under the maintainer's name, with a message like "Based on #123 by @you". You're
  credited in that commit and in the README's Contributors section. Your own commit messages and trailers
  aren't kept.
- **No AI attribution.** Using AI tools is fine, but remove `Co-Authored-By` trailers for AI tools and
  "Generated with" lines. They can't be merged. You're responsible for every line you submit.

## Style

Code: match what's around it. Text: plain, short sentences.

## Code of conduct

Please follow the [code of conduct](CODE_OF_CONDUCT.md).
