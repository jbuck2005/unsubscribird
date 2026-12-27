# Security policy

## Reporting a problem

Please report security problems **privately**: open the repository's **Security** tab and choose
**Report a vulnerability** ([direct link](https://github.com/jbuck2005/unsubscribird/security/advisories/new)).
Only the maintainer sees the report. Please don't open a public issue, pull request or discussion for it.

Report it this way, too, if you find personal data in the repository or its history, such as a camera serial,
an IP address, an email, a token or a clip id.

Include what you found, how to reproduce it, and which version you ran. Leave out your own passwords and tokens,
and any real camera footage. Made-up values are enough to show the problem.

## What to expect

This is a one-person hobby project, so there are no guaranteed response times. The aim is to acknowledge a report
within a week, fix it on `edge` first, then ship the fix in the next release. With your permission, you'll be
credited in the release notes.

## Supported versions

Only the latest release (`main`) and the current `edge` build get fixes.

## Reviewed advisories

**CVE-2026-145808 (Hugging Face Transformers before 5.25.0): not affected.** Reviewed 2026-12-22. Some releases of
this project include an affected version of the library, so a dependency scanner may flag it. The flaw is in the
model server that the `transformers serve` command starts. Nothing in this project starts that server: not the app,
the Docker image, the compose file or the Home Assistant add-on. The app only uses the library to load the OWL-ViT
bird detector inside its own process. This doesn't cover a `transformers serve` that you run yourself.

## Scope

In scope: the web app, the Docker image and compose file, the Home Assistant add-on, and how they store and serve
feeder clips, images and labels. Out of scope: problems in Home Assistant, Vicohome's own apps or cloud, and the
upstream models, which should go to those projects.
