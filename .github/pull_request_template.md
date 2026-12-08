## Motivo del cambio
<!-- ticket y descripción -->

## Riesgo
- [ ] Bajo  - [ ] Medio  - [ ] Alto

## Checklist del revisor
- [ ] El plan no destruye ni reemplaza recursos inesperados
- [ ] No se amplían permisos IAM (o se actualizó la matriz en tests/test_minimo_privilegio.py)
- [ ] No se agregan excepciones a .checkov.yaml sin justificación
- [ ] Impacto en SLO evaluado (latencia p95/p99, disponibilidad)

## Plan de reversión
<!-- canary automático / git revert / redrive -->
