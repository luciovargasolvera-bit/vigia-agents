# Publicación de Vigía — checklist (nada publicado aún)

Estado al preparar esta carpeta (2026-12-19): repo local listo, `git init`
hecho, **sin remote y sin push**. Nada se ha subido a GitHub ni a PyPI.
Publicar requiere el sí explícito de Lucio en cada paso externo.

## Nombre en PyPI (verificado solo lectura, 2026-12-19)
- `vigia` **ya existe** en PyPI: otro proyecto (v0.6.2, red-teaming de LLMs).
  No se puede usar.
- Libres al verificar: `vigia-agents`, `vigia-llmops`, `pyvigia`.
- Esta carpeta quedó preparada como **`vigia-agents`** (reversible: es una
  línea en `pyproject.toml` + los `pip install` del README). El import y el
  CLI siguen siendo `vigia` (`from vigia import Guard`, comando `vigia`).
- [ ] Lucio confirma el nombre final antes de registrar nada en PyPI
      (el nombre libre de hoy puede ocuparse mañana).

## Antes de publicar
- [ ] Revisar que no haya secretos: `git grep -iE "token|secret|password"`
      solo debe dar nombres de variables, nunca valores. `.env` está en
      `.gitignore`.
- [ ] Tests en verde: `pip install -e ".[dev]" && pytest -q`
      (50 tests al preparar; CI en `.github/workflows/ci.yml`, Python
      3.10/3.12).
- [ ] Build local: `python -m build && twine check dist/*`
      (sdist + wheel; verificado al preparar esta carpeta).
- [ ] Opcional: probar en TestPyPI primero
      (`twine upload --repository testpypi dist/*` con cuenta de TestPyPI).
- [ ] Decidir autor/URLs en `pyproject.toml` (`authors`, `[project.urls]`
      con el repo de GitHub real) — no se inventaron.

## GitHub
- [ ] Crear el repo (público o privado) con la cuenta de Lucio.
- [ ] `git remote add origin <url-del-repo>` y primer push de `main`
      (commit inicial pendiente: falta identidad git configurada).
- [ ] Verificar que CI corre en verde en GitHub.
- [ ] Crear el environment `pypi` en Settings → Environments
      (opcional: con reviewers para aprobar cada publicación).

## PyPI con Trusted Publishing (sin tokens)
- [ ] Cuenta en pypi.org con 2FA.
- [ ] En PyPI → Publishing → "Add a pending publisher": proyecto
      `vigia-agents`, owner/repo de GitHub, workflow `publish.yml`,
      environment `pypi`.
- [ ] En GitHub: crear un Release con tag `v0.3.0`. Eso dispara
      `.github/workflows/publish.yml`: tests → build → `twine check` →
      subida OIDC a PyPI. Sin API tokens guardados en ningún lado.
- [ ] Verificar: `pip install vigia-agents` en un venv limpio y
      `vigia doctor`.

## Reglas que se mantienen
- Cada versión nueva: subir `version` en `pyproject.toml` + entrada en
  `CHANGELOG.md` + Release nuevo. PyPI no permite re-subir la misma versión.
- La copia en `agente-propio/vigia/` es la que corre local (puerto 8009);
  esta carpeta es solo para publicar. Si cambia el código, sincronizar
  ambas antes de un release.
