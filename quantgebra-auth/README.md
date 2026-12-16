# quantgebra-auth

Authentication for Quantgebra's Python services: users, local passwords and invitations, OIDC providers, login sessions, and API keys. It answers **who someone is and how they proved it**. Roles live in `quantgebra-rbac`; FastAPI gates and cookies live in `quantgebra-auth-http`; permissions and actors belong to the host application.

Requires Python 3.11+.

```bash
pip install quantgebra-auth
```

## What it does

- **Users.** A user is identified by `issuer` and `subject`, never by email address. Local accounts and service accounts use generated IDs; OIDC users use the provider's issuer and subject. Local and service-account usernames may be email addresses.
- **Local authentication.** Passwords use argon2id. Unknown usernames and wrong passwords follow the same verification path and return the same error. Username and source-address throttling slows repeated failures. Single-use, hashed invite and reset tokens let people choose their passwords.
- **First administrator.** `LocalAuthentication.ensure_first_administrator(session)` creates the pending `admin` account when the database has no users, or a fresh reset link while that account is waiting for a password. The host decides whether local login is enabled and which roles the account receives.
- **OIDC.** Authorization-code flow with PKCE, state, and nonce. ID-token signature, issuer, audience, expiry, subject, and nonce are checked. Provider client secrets are stored with provider records in the database and are never included in provider views. Pending logins are database records: they expire, are consumed once, survive restarts, and can be finished by another server process.
- **Login sessions.** `LoginSessionRecord` stores only the SHA-256 hash of the cookie secret. A newly created session—and a session looked up by its token—carries the transient secret in memory so `quantgebra-auth-http` can set the cookie. The record also carries its CSRF token and the provider-group snapshot from login time.
- **API keys.** Keys authenticate a user directly and never create a login session. Only a hash is stored. Keys may expire, and authentication updates `last_used_datetime` at most once every five minutes. A key may be created for the acting user or for a service account; the host decides who may create service accounts.

## Session and transaction boundary

Every domain operation takes the caller's SQLAlchemy session first. Services do not open or commit transactions. The HTTP handler, CLI command, startup step, or other entry point owns the unit of work.

```python
auth = auth_service.AuthService(session_duration_minutes=480)
local = local_authentication.LocalAuthentication(auth)

with orm.Session(engine, expire_on_commit=False) as session:
    login_session = local.login(session, "admin", password, address)
    session.commit()
```

`AuthService` creates, recognizes, and ends login sessions. It does not build actors, query roles, read HTTP requests, or read configuration from the environment.

OIDC redirect flows use `quantgebra-auth-http.oidc_login_flow.OidcLoginFlow`, which takes a session factory. Provider network calls happen outside database transactions; pending-login consumption commits before the token exchange.

## Storage

Tables use SQLAlchemy 2.0 in the `auth` schema. Queries are static methods on entity classes. Alembic migrations are included and use the independent `auth.auth_alembic_version` version table:

```python
engine = sqlalchemy.create_engine("postgresql+psycopg://user:password@host/database")
auth_schema.upgrade(engine)
```

For SQLite, `auth_schema.make_sqlite_engine(url)` configures schema translation, foreign keys, and the in-memory connection pool. UTC datetimes retain their timezone on SQLite and PostgreSQL.

Revision `0003` upgrades the earlier group-based schema to stable role and provider IDs and adds database-backed pending logins. Bearpond imports any legacy file-based provider secrets during server startup when the corresponding database record has no secret.

## Layout

```text
core/    users, login sessions, provider groups, schema, token hashing, and AuthService
local/   passwords, invitations, throttling, and local authentication
oidc/    provider settings and records, OIDC authentication, and pending login records
apikey/  API-key records and authentication
```

Related distributions:

- [`quantgebra-rbac`](../quantgebra-rbac): roles, memberships, and provider-group mappings.
- [`quantgebra-auth-http`](../quantgebra-auth-http): FastAPI session/API-key gates, cookies, request origins, and OIDC redirects.

## Development

```bash
pip install -e bearpond-protocol -e "quantgebra-auth[dev]" -e quantgebra-rbac -e quantgebra-auth-http
python -m pytest tests/quantgebra_auth
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).
