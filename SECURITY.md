# Security policy

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's private
reporting instead: open the **Security** tab of the repository and choose
**Report a vulnerability**.

Include the affected version, what you found, and steps to reproduce it. You
will get a reply as soon as the maintainer can respond.

## Scope notes

brave-client runs a browser on your machine and sends your queries to Brave.
The library adds no telemetry of its own. The ShardX browser engine makes its
own network requests (for example to download the engine, and to detect the
timezone and location when the `auto` settings are used). Proxy credentials are
omitted from brave-client's own log messages.
