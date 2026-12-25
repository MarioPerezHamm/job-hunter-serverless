# Job Hunter

Asistente serverless para encontrar vacantes, filtrar oportunidades según un perfil profesional, preparar una hoja de vida adaptada y solicitar aprobación humana antes de contactar al reclutador.

## Flujo

1. Busca publicaciones recientes y recopila el texto visible de cada resultado.
2. Analiza idioma, salario, experiencia, ubicación, requisitos y canales de contacto.
3. Verifica los datos de correo. Solo habilita el envío Gmail cuando el buzón figura como entregable; las direcciones inciertas quedan fuera del botón de envío.
4. Genera un CV ATS en PDF con el perfil privado configurado para el candidato.
5. Publica una tarjeta en Discord. La persona revisa la vacante y decide si envía el correo o continúa por WhatsApp.
6. Guarda vacantes, decisiones y deduplicación para evitar repetir resultados.

El sistema no envía postulaciones automáticamente: Discord mantiene una aprobación humana antes de cada envío.

## Arquitectura AWS

| Responsabilidad | Servicio |
| --- | --- |
| Rutas HTTP para Discord y operaciones manuales | API Gateway HTTP API + AWS Lambda |
| Búsqueda diaria a las 7:00 a. m. de Colombia | Amazon EventBridge Scheduler |
| Vacantes y URLs ya procesadas | Amazon DynamoDB, capacidad bajo demanda |
| Análisis y generación de CV | Amazon Bedrock Converse API |
| Credenciales y perfil del candidato | AWS Secrets Manager |
| Envío de postulaciones | Gmail SMTP |
| Búsqueda web | Amazon Bedrock AgentCore Web Search |
| Aprobación y notificaciones | Discord HTTP Interactions |

El proyecto conserva una ruta de configuración para la versión GCP existente (Cloud Run, Cloud Scheduler, Firestore y Gemini). La infraestructura de AWS está en [`aws/template.yaml`](aws/template.yaml); la guía de configuración está en [`aws/README.md`](aws/README.md).

## Requisitos

- Python 3.12 o Docker para construir la imagen Lambda.
- AWS CLI v2 y AWS SAM CLI para desplegar en AWS.
- Una cuenta AWS con permisos para Lambda, API Gateway, DynamoDB, EventBridge Scheduler, Secrets Manager, IAM y Bedrock.
- Amazon Bedrock AgentCore Web Search, Gmail SMTP con contraseña de aplicación, Discord HTTP Interactions y Verifalia.

## Desarrollo local

1. Crea un entorno virtual e instala dependencias:

   ```bash
   python -m venv .venv
   # Windows PowerShell
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copia `app/resources/cv_base.example.md` a `app/resources/cv_base.md` y reemplaza la plantilla con información real del candidato. El archivo de perfil está ignorado por Git.
3. Copia `.env.example` a `.env` y configura las integraciones necesarias.
4. Inicia la API:

   ```bash
   uvicorn app.main:app --reload
   ```

5. Comprueba `http://localhost:8000/health`.

## Seguridad y datos privados

- `.env`, el perfil base y los CV personales están excluidos de Git.
- La plantilla AWS recibe un ARN de Secrets Manager. Lambda obtiene de allí las credenciales Gmail, Discord, Verifalia y el perfil privado. AgentCore Web Search usa permisos IAM, sin clave de Google CSE.
- No subas archivos `.env`, contraseñas de aplicación, tokens, perfiles personales ni CV reales a GitHub.
- El endpoint de Discord valida la firma Ed25519. Las rutas administrativas siguen protegidas por el token de Scheduler.

## Estructura

```text
app/                 API FastAPI, análisis, validación, CV y adaptadores de datos
aws/template.yaml    Infraestructura AWS con SAM/CloudFormation
cv/README.md         Indicaciones para recursos CV locales
Dockerfile           Imagen actual de Cloud Run
Dockerfile.lambda    Imagen de Lambda
```

## Estado

La infraestructura AWS y los adaptadores de Lambda, DynamoDB y Bedrock están en preparación. La publicación en GitHub y el despliegue AWS se harán después de revisar el contenido y validar la configuración final.
