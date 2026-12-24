# Reporting vulnerabilities

Please do **not** open a public issue. On GitHub, use the **Security** tab and then **Report a vulnerability**.
Only the maintainers can see such a report.

Helpful details are the version, the Windows version, steps to reproduce and a sample file **you created yourself**. Do not send real applications,
proposals or other documents with personal data.

## What counts as a vulnerability

- Text from a blocked document, a report or an original gets out via REST or MCP
- A release without the required permissions, or bypassing the sign-in or the area limits
- Breaking out of the scan process with a crafted file
- Hidden text in a supported format that is released automatically

The known gaps are listed in [docs/TECHNICAL.md](docs/TECHNICAL.md), section 12, and in [docs/GATEWAY.md](docs/GATEWAY.md), section 6.
New ways around the checks that are not listed there are welcome.

## Supported versions

Only the latest version receives fixes. The project is maintained without a promised response time.
