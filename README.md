# AC Telemetry

Aplicación de escritorio para un sistema de telemetría de Assetto Corsa.

## Qué incluye

- Lectura del mapa de memoria compartida `Local\\acpmf_physics` en Windows.
- Modo simulación para probar el sistema sin tener Assetto Corsa abierto.
- Aplicación nativa de Windows con ventana de datos en tiempo real.
- Servidor HTTP opcional con `--web` para futuras integraciones.
- Gráficas históricas en tiempo real de acelerador, freno, RPM y marcha en el escritorio y el dashboard web; la marcha se representa como una señal escalonada.
- Pantalla Track Map con los mapas originales de Assetto Corsa y posición del coche en vivo.

## Arranque rápido

Requiere Python 3.11 o posterior.

```powershell
python -m pip install -e .
python -m ac_telemetry --simulate
```

Se abrirá la aplicación de escritorio. Para usar el dashboard web opcional: `python -m ac_telemetry --simulate --web`.

Con Assetto Corsa abierto y el plugin de shared memory activo:

```powershell
python -m ac_telemetry
```

El proyecto está preparado para crecer hacia almacenamiento de vueltas, análisis de sectores, comparación de vueltas y overlays.

## Arquitectura inicial

`source.py` obtiene una muestra, `server.py` la expone como JSON y `dashboard.html` la representa. La fuente real y el simulador implementan la misma interfaz, para poder probar sin depender del juego.

