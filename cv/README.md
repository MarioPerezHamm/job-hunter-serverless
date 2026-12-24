# Carpeta de Hojas de Vida (`/cv`)

Coloca aquí tus dos hojas de vida en formato PDF **antes de construir la imagen Docker** para Cloud Run:

1. `CV_Tecnico_Ingenieria.pdf` — Para vacantes de soporte técnico, telecomunicaciones, mantenimiento o plantas industriales.
2. `CV_Operativo_General.pdf` — Para vacantes de logística, bodega, producción, comercio, punto de venta o vigilancia (sin parecer sobrecalificado).

El `Dockerfile` copia esta carpeta directamente a `/cv` dentro del contenedor.
