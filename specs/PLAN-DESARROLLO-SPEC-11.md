 n n        

# Plan de Desarrollo — SPEC-11 (Seguridad Ofensiva, WAF e Interoperabilidad)

Documento de planificación técnica para implementar [11_security_pentesting_and_waf.md](./11_security_pentesting_and_waf.md) sin modificar la especificación original ni romper los contratos existentes (`SPEC-02`, `SPEC-05`, `SPEC-10`).

---

## Resumen de Arquitectura Objetivo

```text
[ Cliente / Otro Microservicio / Atacante ]
                    │
                    ▼
[ Capa 1: Agente Protector (NGINX + ModSecurity WAF / OWASP CRS) ]
   ├── Filtra SQLi, XSS, RCE, Path Traversal y escáneres (403 ProblemDetails)
   ├── Preserva Authorization, X-Correlation-ID, traceparent, Idempotency-Key, X-Channel
   └── Emite logs listos para recolección ELK (SPEC-10)
                    │
                    ▼
[ Capa 2: Hardening Interno en FastAPI (usd-deposit-service) ]
   ├── Rate Limiting (429 ProblemDetails + Retry-After, excluye /health/*)
   ├── Security Headers Middleware
   ├── CORS configurable por entorno (ENV)
   ├── Validación estricta Pydantic (extra="forbid" en DTOs y sub-DTOs)
   └── Control de superficie (/docs, /redoc, /openapi.json y Server header)
```

---

## Tareas (Tasks)

### Task 1 — Configuración de seguridad por entorno (`SEC-CONF-001`)

**Objetivo:** Exponer mediante variables de entorno el comportamiento adaptable entre `development` y `production` sin tocar código fuente.

- [X] **1.1** Actualizar `src/core/config.py` (`Settings`):
  - `CORS_ALLOWED_ORIGINS: str = ""` (en `development`, si está vacío resuelve a `["*"]`; en `production`, lista explícita separada por comas o `[]`).
  - `DOCS_ENABLED: Optional[bool] = None` (si es `None`, `True` cuando `ENV != "production"` y `False` en `production`).
  - `RATE_LIMIT_ENABLED: bool = True`
  - `RATE_LIMIT_REQUESTS_PER_MIN: int = 120`
  - `MODSEC_RULE_ENGINE: str = "On"` (`On` | `DetectionOnly` | `Off`)
- [X] **1.2** Actualizar `.env.example`, `docker-compose.yml` y `k8s/configmap.yaml` con las nuevas variables y valores seguros por defecto.
- [X] **Criterio de terminado:** La configuración carga sin errores tanto en `development` como en `production` y las propiedades derivadas (`cors_origins_list`, `docs_active`) devuelven los valores esperados.

---

### Task 2 — Capa 2: Hardening interno de la aplicación (`DEFENSE-001` §3.2 y `SEC-INT-001`)

**Objetivo:** Proteger el proceso FastAPI con defensa en profundidad manteniendo respuestas RFC 9457 (`ProblemDetails`) y cabeceras de interoperabilidad.

- [X] **2.1** Crear `src/core/security.py` con componentes desacoplados:
  - `SecurityHeadersMiddleware`: inyecta en toda respuesta:
    - `X-Content-Type-Options: nosniff`
    - `X-Frame-Options: DENY`
    - `Referrer-Policy: no-referrer`
    - `Cache-Control: no-store`
    - `Permissions-Policy: geolocation=(), microphone=(), camera=()`
    - `Strict-Transport-Security: max-age=31536000; includeSubDomains` (cuando `ENV == "production"` o `x-forwarded-proto == "https"`).
  - `RateLimitMiddleware`: ventana deslizante de 60s por IP/cliente (o `X-Forwarded-For`), configurable con `RATE_LIMIT_ENABLED` y `RATE_LIMIT_REQUESTS_PER_MIN`.
    - Excluye `/health/live` y `/health/ready`.
    - Ante exceso devuelve `429 Too Many Requests` en formato `ProblemDetails` (`Content-Type: application/problem+json`), con headers `Retry-After` y `X-Correlation-ID`.
    - Registra evento estructurado con `correlation_id` compatible con `SPEC-10`.
- [X] **2.2** Actualizar `src/main.py`:
  - Condicionar `docs_url`, `redoc_url` y `openapi_url` de `FastAPI(...)` según `settings.docs_active`.
  - Configurar `CORSMiddleware` usando `settings.cors_origins_list` (permitiendo headers de integración: `Authorization`, `X-Correlation-ID`, `traceparent`, `Idempotency-Key`, `X-Idempotency-Key`, `X-Channel`, `Content-Type`).
  - Registrar `SecurityHeadersMiddleware` y `RateLimitMiddleware`.
  - Agregar `@app.exception_handler(Exception)` para devolver `500` `ProblemDetails` genérico (`ERR_INTERNAL_SERVER`) sin filtrar stacktraces ni consultas SQL.
- [X] **2.3** Endurecer `src/schemas/deposit_dto.py`:
  - Añadir `model_config = ConfigDict(extra="forbid")` en `OriginDetailsDTO` y `AmlDeclarationDTO` (complementando `DepositCreateRequest`).
- [X] **2.4** Ocultar versión del servidor (`Server: uvicorn`) agregando `--no-server-header` en `Dockerfile` y `docker-compose.yml` si aplica.
- [X] **Criterio de terminado:** Todas las respuestas llevan security headers, `extra="forbid"` rechaza campos anidados con `422`, el rate limiter responde `429` RFC 9457 sin afectar `/health/*` y los errores `500` no filtran detalles internos.

---

### Task 3 — Capa 1: Agente Protector WAF (`owasp/modsecurity-crs:nginx`) (`DEFENSE-001` §3.1)

**Objetivo:** Desplegar un proxy WAF perimetral desacoplado mediante Docker Compose overlay sin romper peticiones legítimas entre microservicios.

- [X] **3.1** Crear `docker-compose.security.yml`:
  - Servicio `waf-proxy` basado en `owasp/modsecurity-crs:nginx`.
  - Variables: `PROXY=1`, `BACKEND=http://usd-deposit-service:8000`, `MODSEC_RULE_ENGINE=${MODSEC_RULE_ENGINE:-On}`.
  - Expone el puerto de entrada protegido (ej. `8080:8080` o `8000`) y depende de `usd-deposit-service`.
- [X] **3.2** Crear archivos de configuración en `security/waf/`:
  - Configuración NGINX para preservar `Authorization`, `X-Correlation-ID`, `traceparent`, `Idempotency-Key`, `X-Idempotency-Key`, `X-Channel` y `Content-Type` (`application/json`, `application/problem+json`).
  - Respuesta JSON estandarizada (`403 Forbidden`) en formato `ProblemDetails` con `correlation_id` ante bloqueos del WAF.
  - Exclusiones controladas de OWASP CRS (tuning) para evitar falsos positivos con UUIDs, montos decimales USD y payloads JSON bancarios.
  - Salida de logs estructurados/accesibles para recolección ELK (`SPEC-10`).
- [X] **Criterio de terminado:** `docker compose -f docker-compose.yml -f docker-compose.security.yml config -q` valida sin errores, tráfico legítimo pasa con `200`/`201` y ataques SQLi/XSS devuelven `403`.

---

### Task 4 — Escaneo Dinámico Automatizado DAST con OWASP ZAP (`PENTEST-001` §2.1)

**Objetivo:** Contar con scripts reproducibles para ejecutar auditoría DAST antes y después de activar las defensas.

- [X] **4.1** Crear scripts en `security/zap/`:
  - `run_zap_scan.ps1` (Windows PowerShell) y `run_zap_scan.sh` (Linux/CI).
  - Ejecutan `ghcr.io/zaproxy/zaproxy:stable` (`zap-api-scan.py`) apuntando a `openapi.yaml` contra la URL objetivo (directa sin WAF para baseline "Antes", y tras el WAF para "Después").
  - Generan reportes HTML/JSON en `security/reports/`.
- [X] **4.2** Agregar `security/reports/.gitignore` para evitar subir artefactos temporales de escaneo al repositorio.
- [X] **Criterio de terminado:** Los scripts ejecutan correctamente contra entorno local/Docker y producen reportes comparativos Antes vs. Después.

---

### Task 5 — Suite automatizada de Pentesting (`tests/test_security_pentest.py`) y verificación (`PENTEST-001` §2.2)

**Objetivo:** Automatizar las pruebas de seguridad inspiradas en **OWASP API Security Top 10** dentro de `pytest`.

- [X] **5.1** Crear `tests/test_security_pentest.py` cubriendo:
  1. **Mass Assignment / Schema Fuzzing:** envío de campos extra en raíz (`is_approved`, `balance`, `status`, `institution_id`) y dentro de `origin_details` / `aml_declaration` → rechazo `422`.
  2. **Input Abuse:** montos negativos/cero, >2 decimales, cadenas mayores al máximo permitido, payloads con SQLi/XSS y caracteres de control.
  3. **Rate Limiting / DoS:** ráfaga concurrente superando `RATE_LIMIT_REQUESTS_PER_MIN` → respuestas `429` en `application/problem+json` con `Retry-After` y `X-Correlation-ID`, verificando que `/health/live` y `/health/ready` sigan devolviendo `200`.
  4. **Security Headers, CORS y Docs por entorno:** validación de cabeceras de seguridad, CORS estricto en `production` vs `development`, y ocultamiento (`404`) de `/docs`, `/redoc` y `/openapi.json` en `production`.
  5. **Information Disclosure:** errores `422` y fallos internos provocados (`500`) retornan `ProblemDetails` sin stacktraces, rutas de archivos ni sentencias SQL.
  6. **Interoperabilidad:** preservación de `X-Correlation-ID`, `traceparent`, `Idempotency-Key`, `X-Idempotency-Key`, `X-Channel` y `Authorization`.
  7. **WAF & Config:** validación estructural de `security/waf/` y preservación de cabeceras de interoperabilidad.
- [X] **5.2** Ejecutar verificación final:
  - `pytest -v` (suites funcional `test_deposits_api.py`, ELK `test_logging_elk.py` y pentest `test_security_pentest.py`).
  - `docker compose -f docker-compose.yml -f docker-compose.security.yml config -q`.
- [X] **Criterio de terminado:** 100% de los tests en verde sin romper ninguna prueba funcional previa ni la interoperabilidad.

---

## Orden de Ejecución Recomendado

1. **Task 1** (Variables y `Settings`) → base de configuración.
2. **Task 2** (Hardening FastAPI + DTOs) → Capa 2 lista y testeable en `pytest`.
3. **Task 5** (Suite `tests/test_security_pentest.py`) → valida Capa 2 de inmediato en local.
4. **Task 3** (Contenedor WAF + `docker-compose.security.yml`) → Capa 1 perimetral.
5. **Task 4** (Scripts OWASP ZAP) → evidencia DAST Antes vs. Después sobre el stack completo.
