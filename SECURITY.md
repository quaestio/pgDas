# Security policy

## Supported versions

Security fixes are made in the latest release only.

| Version | Supported |
|---|---|
| 1.1.x | Yes |
| 1.0.x | No: [upgrade](UPGRADING.md) |

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**, or go to
<https://github.com/quaestio/pgDas/security/advisories/new>.

Please include:

- the PGDAS version (shown in the footer), the PostgreSQL version, and the mode (dedicated or shared);
- the steps to reproduce it, and what someone could do with it;
- the access level of the account used.

Do not include real passwords, keys or data from your servers.

Please test only on an installation you run yourself, and give time for a fix before publishing details. Fixed problems are
listed under **Security** in the [changelog](CHANGELOG.md).
