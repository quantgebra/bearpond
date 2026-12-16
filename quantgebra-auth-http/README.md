# quantgebra-auth-http

The FastAPI side of `quantgebra-auth`: login-session cookies, session and API-key gates, request origins, and OIDC redirect flows.

The host application supplies actor construction and access decisions. This package authenticates credentials without deciding what the resulting actor may do.

## Development

```bash
pip install -e quantgebra-auth -e "quantgebra-auth-http[dev]"
python -m pytest tests
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).
