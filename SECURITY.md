# Security policy

This panel stores CNICs, addresses, PPPoE passwords and connection history. Please report vulnerabilities privately.

## Reporting

Use GitHub's **"Report a vulnerability"** button (Security tab → Advisories) on this repository. Do not open a public issue for a security problem.

Include the version, the steps to reproduce, and the impact. You will get an answer within 7 days.

## Supported versions

Only the latest release receives security fixes.

## Scope notes

- Router ↔ server traffic (RADIUS, NAT syslog to Alog) is designed for a trusted local LAN and is not encrypted. Routing it over the Internet is an unsupported deployment.
- Secrets live in `/etc/icpanel/icpanel.env` (mode 600). Never commit an `install.conf`, `.env` or generated `.rsc` file.
