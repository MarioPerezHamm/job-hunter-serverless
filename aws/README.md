# Despliegue AWS

Esta plantilla despliega una API FastAPI en Lambda detrás de API Gateway HTTP API. EventBridge Scheduler invoca la misma función como tarea diaria sin pasar por el límite de espera de API Gateway.

## Recursos

- Lambda (imagen de contenedor, Python 3.12, timeout de tarea diaria de hasta 30 minutos).
- API Gateway HTTP API para `/health`, Discord HTTP Interactions y rutas manuales.
- EventBridge Scheduler: `cron(0 7 * * ? *)`, zona `America/Bogota`.
- Tablas DynamoDB bajo demanda para vacantes y URLs vistas.
- Amazon Bedrock Converse para búsqueda estructurada, clasificación y CV.
- Amazon Bedrock AgentCore Web Search para localizar vacantes desde Lambda con permisos IAM.
- Secrets Manager para credenciales y perfil privado.

AgentCore Web Search ofrece 5.000 consultas gratis al mes; después cuesta USD 7 por cada 1.000 consultas. La búsqueda se habilita con el permiso IAM de la plantilla y no requiere guardar una API key de Google. El scheduler está deshabilitado por defecto hasta que la cuenta tenga cuota de inferencia Bedrock activa. Tras confirmarla, vuelve a desplegar con `DailyScheduleState=ENABLED`.

La Lambda no se conecta a una VPC. Eso evita crear NAT Gateway para llamar AgentCore y consultar páginas públicas, Discord, Verifalia y Gmail SMTP.

## Preparar la cuenta

Inicia sesión con AWS CLI y confirma la cuenta y la región. La configuración revisada para este proyecto usa `us-east-2`:

```powershell
aws login
aws sts get-caller-identity
aws configure set region us-east-2
```

Instala Docker Desktop, AWS CLI v2 y AWS SAM CLI. La imagen usa la arquitectura `x86_64`.

## Crear el secreto

Crea un secreto en AWS Secrets Manager y guarda un objeto JSON con estas claves. Pega tus valores en la consola de AWS; no los guardes en este repositorio:

```json
{
  "scheduler_secret_token": "<token-largo-aleatorio>",
  "discord_bot_token": "<Discord-bot-token>",
  "discord_public_key": "<Discord-public-key-hex>",
  "discord_channel_id": "<Discord-channel-ID>",
  "gmail_sender_email": "<cuenta-Gmail>",
  "gmail_app_password": "<contraseña-de-aplicación>",
  "candidate_name": "<nombre-del-candidato>",
  "candidate_phone": "<teléfono-del-candidato>",
  "candidate_location": "<ubicación-y-disponibilidad>",
  "candidate_linkedin": "<URL-de-LinkedIn>",
  "candidate_github": "<URL-de-GitHub>",
  "candidate_portfolio": "<URL-del-portafolio>",
  "verifalia_username": "<usuario-de-Verifalia>",
  "verifalia_password": "<contraseña-de-Verifalia>",
  "cv_base_markdown": "<contenido-privado-de-cv_base.md>"
}
```

Copia el ARN del secreto para el parámetro `ApplicationSecretArn`.

## Construir y desplegar

Desde la raíz del repositorio:

```powershell
sam build --template-file aws/template.yaml
sam deploy --guided --template-file .aws-sam/build/template.yaml --resolve-image-repos --capabilities CAPABILITY_IAM
```

En el asistente de despliegue:

- Ingresa el ARN de Secrets Manager en `ApplicationSecretArn`.
- Mantén `us.amazon.nova-lite-v1:0` en `BedrockModelId` inicialmente; cámbialo solo por un inference profile activo y actualiza la política IAM para sus modelos subyacentes.
- Elige `us-east-2` como región.
- Permite que SAM cree el repositorio ECR para la imagen.

Después del despliegue, copia `ApiUrl` desde las salidas de CloudFormation y configura Discord con `<ApiUrl>/discord-interactions` como Interactions Endpoint URL. El endpoint valida la firma de Discord antes de procesar interacciones.

## Datos de correo

AWS usa la misma cuenta Gmail SMTP y contraseña de aplicación que la versión actual. No se configura Amazon SES. El sistema no ofrece el botón Gmail cuando el buzón del destinatario no queda confirmado por Verifalia; la ruta de WhatsApp sigue disponible cuando el anuncio incluye un número válido.

## Eliminar la infraestructura

Cuando quieras retirar el despliegue, revisa el contenido que quieras conservar y ejecuta `sam delete` con el mismo perfil y región. La tabla de vacantes tiene recuperación a un punto en el tiempo, por lo que la eliminación del stack también elimina los datos de esa tabla; exporta lo que necesites antes.
