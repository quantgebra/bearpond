# BearPond Screenshots

[← Back to README](../README.md)

<a id="repository-browser"></a>
## Repository Browser and Commit History

Browse S3-style Hive partition directories (`exchange=NYSE/year=2026`), inspect file sizes and SHA-256 digests, download files directly, review recent `+added -removed ~updated` commits, and jump to commit history or repository settings.

<p>
  <img src="./images/repo-browser.png" alt="BearPond — Repository browser and commit history" width="100%">
</p>

<a id="repositories-dashboard"></a>
## Repositories Dashboard

View aggregate file counts and storage across all readable repositories, filter repositories as you type, download the bundled `bearpond-server` agent skill archive, and open the new-repository creation page.

<p>
  <img src="./images/repos-overview.png" alt="BearPond — Repositories dashboard" width="100%">
</p>

<a id="repository-settings"></a>
## Repository Settings and Danger Zone

Copy the repository's `bearpond clone` command, inspect global and repository-scoped role permissions, and delete a repository through a GitHub-style modal confirmation dialog requiring the repository name.

<p>
  <img src="./images/repo-settings.png" alt="BearPond — Repository settings, role access, and danger zone" width="100%">
</p>

<a id="access-control"></a>
## Role-Based Access Rules and OIDC Group Mappings

Configure global and per-repository `Read`, `Write`, and `Administer` role rules, connect OpenID Connect providers with dry-run login and claim inspection, and map OIDC provider groups directly to BearPond roles.

<p>
  <img src="./images/rbac-access.png" alt="BearPond — Role rules, OIDC providers, and group mappings" width="100%">
</p>
