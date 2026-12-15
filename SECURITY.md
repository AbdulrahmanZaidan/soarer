# Security

Soarer is experimental and has not had a security review. Do not use it for programs
that handle untrusted input in production.

If you find a security problem (for example in the runtime, the `net` module, the JSON
parser, the package manager or the installer), please report it privately through
GitHub's "Report a vulnerability" button on the repository's Security tab rather than in
a public issue. If that button is not there, open an issue that only asks for a private
way to report, without the details. Fixes go into the next release.

`install.sh` downloads only from this repository's GitHub releases over HTTPS and checks
each archive's SHA-256 before installing it.
