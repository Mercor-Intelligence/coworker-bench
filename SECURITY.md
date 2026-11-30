# Security

## Report a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub's
private vulnerability reporting: open this repository's **Security** tab and choose
**Report a vulnerability**. GitHub's guide to that form is
[Privately reporting a security vulnerability](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability).

Say what is affected (a file, a command or a container), how to reproduce it, and what an attacker
could do with it. The report, and the advisory thread that follows, stay private between you and
the maintainers until a fix is published.

## Scope

The world runs model-written code and tool calls inside containers. The trust model says what the
agent and the coworkers may reach. It is in
[src/coworker_bench/environment/README.md](src/coworker_bench/environment/README.md#trust-model).

A way for the agent under test to read the task's checks or the gold answer, to write the final snapshot, or to
reach the grader or the judge is in scope.
