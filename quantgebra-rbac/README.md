# quantgebra-rbac

Roles for Quantgebra services: administrator-assigned user memberships and mappings from OIDC provider groups to roles.

This package builds on `quantgebra-auth`. Authentication identifies the user; the host application decides which permissions an actor receives from their roles.

## Development

```bash
pip install -e quantgebra-auth -e "quantgebra-rbac[dev]"
python -m pytest tests
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).
