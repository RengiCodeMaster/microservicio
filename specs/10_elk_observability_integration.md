# SPEC-10 — Integración de Observabilidad y Logging Centralizado (ELK Stack)

Versión: 1.0. Complementa a `SPEC-05 (OBS-001)` y `SPEC-08` para el envío, indexación y visualización centralizada de logs en entornos locales (Docker Compose), centrales compartidos y Kubernetes (EKS).

---

## 1. Propósito y Principios de Diseño (ELK-001)

El microservicio sigue el principio **12-Factor App (XI — Logs)**: la aplicación nunca gestiona ni persiste archivos `.log` en el sistema de archivos local del contenedor. Todo evento se emite como un flujo estructurado en JSON hacia `stdout`, permitiendo recolectar y correlacionar trazas entre múltiples microservicios sin acoplamiento fuerte.

### Objetivos clave
1. **Cero impacto en disponibilidad (Resiliencia):** Un fallo, saturación o caída del servidor ELK central nunca debe detener ni degradar las respuestas HTTP del microservicio.
2. **Desacoplamiento por configuración:** Cambiar entre modo local (`stdout`), envío a un ELK local, o envío a un servidor central externo requiere únicamente variables de entorno, sin modificar código fuente.
3. **Trazabilidad distribuida:** Toda petición propaga y registra `correlation_id` (`X-Correlation-ID`), permitiendo reconstruir transacciones de punta a punta entre microservicios (*Billetera → Depósitos → Cuentas*) dentro de Kibana.

---

## 2. Contrato de Eventos JSON (ELK-002)

Cada línea emitida por `src/core/logging.py` (`JSONFormatter`) cumple con `SPEC-05 (OBS-001)` y `SEC-002`:

| Campo | Tipo | Obligatorio | Descripción |
| --- | --- | --- | --- |
| `timestamp` | string (ISO-8601 UTC) | Sí | Marca de tiempo exacta; Logstash la mapea a `@timestamp`. |
| `level` | string | Sí | Nivel (`INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
| `service` | string | Sí | Identificador del microservicio (`APP_NAME`, por defecto `usd-deposit-service`). |
| `environment` | string | Sí | Entorno de ejecución (`ENV`: `development`, `staging`, `production`). |
| `logger` | string | Sí | Nombre del logger (`usd_deposit_service`). |
| `message` | string | Sí | Descripción legible del evento o resumen HTTP. |
| `correlation_id` | string (UUID) | Recomendado | Identificador propagado vía header `X-Correlation-ID`. |
| `deposit_id` | string | Condicional | Presente en operaciones sobre un depósito. |
| `channel` | string | Condicional | Canal de origen (`BRANCH`, `ATM`, `PARTNER`, `WEB`, `MOBILE`). |
| `target_account_id_masked` | string | Condicional | Cuenta enmascarada (últimos 4 dígitos; nunca en texto plano). |
| `amount` | float | Condicional | Monto de la operación en USD. |
| `duration_ms` | float | Condicional | Latencia de la petición o llamada externa en milisegundos. |
| `exception` | string | Condicional | Stacktrace controlado cuando `exc_info` está activo. |

> **Privacidad (SEC-002):** Nunca se registran tokens JWT, contraseñas, payloads completos, documentos de identidad ni números de cuenta sin enmascarar.

---

## 3. Modos de Integración Soportados (ELK-003)

El proyecto queda preparado para tres escenarios de integración sin cambios de código:

### Modo A: Estándar Cloud-Native (`stdout` + Agente Recolector) — *Recomendado en Producción/EKS*
* `LOGSTASH_ENABLED=false` (valor por defecto).
* El microservicio emite JSON únicamente a `stdout`.
* Un agente externo (**Filebeat** con `elk/filebeat/filebeat.yml` en Docker, o **Filebeat/Fluent Bit DaemonSet** en Kubernetes EKS) lee los logs del contenedor y los despacha al clúster Logstash/Elasticsearch central.
* **Ventaja:** Cero sobrecarga de red o CPU en el proceso FastAPI.

### Modo B: Envío Directo Asíncrono (`QueueHandler` + TCP) — *Para Demo Local o Logstash Central Remoto*
* `LOGSTASH_ENABLED=true`, `LOGSTASH_HOST=<host-destino>`, `LOGSTASH_PORT=50000`.
* `src/core/logging.py` utiliza `logging.handlers.QueueHandler` + `QueueListener` en un hilo secundario (cola acotada de 1000 eventos) y `TCPLogstashHandler` con timeout de `1.0s`.
* **Ventaja:** No bloquea el event loop asíncrono de FastAPI y tolera caídas del colector sin lanzar excepciones hacia la API.

### Modo C: Stack ELK Local Completo (Docker Compose Overlay)
* Se levanta mediante `docker-compose.elk.yml` sobre `docker-compose.yml`.
* Incluye `elasticsearch:8.11.1` (JVM limitada a 512 MB), `logstash:8.11.1` (256 MB, puertos `50000` TCP JSON y `5044` Beats) y `kibana:8.11.1` (puerto `5601`).

---

## 4. Configuración y Variables de Entorno (ELK-004)

| Variable | Valor por defecto | Descripción |
| --- | --- | --- |
| `APP_NAME` | `usd-deposit-service` | Campo `service` en los logs e índice de Elasticsearch. |
| `ENV` | `development` | Campo `environment` para filtrar por ambiente en Kibana. |
| `LOG_LEVEL` | `INFO` | Umbral mínimo de registro. |
| `LOGSTASH_ENABLED` | `false` | Activa (`true`) o desactiva (`false`) el envío directo TCP a Logstash. |
| `LOGSTASH_HOST` | `logstash` | Hostname o IP del servidor Logstash (local o central externo). |
| `LOGSTASH_PORT` | `50000` | Puerto TCP `json_lines` en Logstash. |
| `LOGSTASH_TIMEOUT_SEC` | `1.0` | Timeout máximo por envío TCP en el hilo secundario. |

### Cómo conectar a un servidor central externo en el futuro
Si se dispone de un servidor ELK centralizado (por ejemplo, en una instancia EC2 o servicio compartido):
1. **Con Filebeat (recomendado):** Configurar `LOGSTASH_HOST=<IP_CENTRAL>` y `LOGSTASH_BEATS_PORT=5044` en el agente Filebeat (`elk/filebeat/filebeat.yml`).
2. **Directo desde el microservicio:** Definir en `.env` o en `k8s/configmap.yaml`:
   ```env
   LOGSTASH_ENABLED=true
   LOGSTASH_HOST=<IP_O_DOMINIO_CENTRAL>
   LOGSTASH_PORT=50000
   ```

---

## 5. Operación y Verificación en Kibana (ELK-005)

### Comandos de ejecución local
```bash
# Levantar microservicio + PostgreSQL + Mock + Stack ELK completo
docker compose -f docker-compose.yml -f docker-compose.elk.yml up -d --build

# Verificar salud de Elasticsearch
curl http://localhost:9200/_cat/health?v
```

### Visualización en Kibana (`http://localhost:5601`)
1. Ir a **Stack Management → Data Views → Create data view**.
2. **Name:** `usd-deposit-service` | **Index pattern:** `usd-deposit-service-*` | **Timestamp field:** `@timestamp`.
3. En **Discover**, utilizar consultas KQL de ejemplo:
   * Trazar una transacción distribuida: `correlation_id : "<uuid>"`
   * Filtrar errores: `level : "ERROR"`
   * Detectar peticiones lentas (> 500 ms): `duration_ms > 500`
