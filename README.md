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

## Tiempos

La pestaña **Tiempos** muestra la clasificación en escritorio y web. Para probarla sin el juego, usa `--simulate` o `--simulate --web`. La demostración incluye diez pilotos y alterna entre carrera, clasificación y Hotlap.

La memoria estándar de Assetto Corsa permite mostrar tu coche. Para ver a los demás pilotos, usa **Custom Shaders Patch (CSP)** con las aplicaciones Lua activas. Copia la carpeta [ACTiming](apps/lua/ACTiming) en `assettocorsa/apps/lua/` y abre una sesión nueva. El complemento se carga en segundo plano. Desde la barra de aplicaciones del juego puedes abrir **AC Telemetry · Tiempos** para consultar el número de pilotos que publica.

ACTiming lee el [estado de cada coche de CSP](https://github.com/ac-custom-shaders-patch/acc-lua-sdk/blob/main/common/ac_state.lua) y publica la clasificación en una [página local de memoria compartida](https://github.com/ac-custom-shaders-patch/acc-lua-sdk/blob/main/common/ac_extras_connectmmf.lua). No requiere configurar puertos en el juego. La captura actualiza la tabla cinco veces por segundo y la web la consulta en `/api/standings`. Los datos de los rivales no se guardan en los archivos de vueltas.

- En carrera se usa la posición de CSP. GAP e INT son las estimaciones de CSP respecto al líder y al piloto anterior, en segundos.
- En entrenamientos, clasificación y Hotlap se comparan las mejores vueltas válidas. Los pilotos sin marca quedan al final.
- Cada sector muestra el parcial actual cuando está disponible y, en su defecto, el de la vuelta anterior. El morado indica el mejor tiempo de la sesión, el verde la mejor marca personal, el amarillo un tiempo sin mejora y el gris la ausencia de datos de comparación.
- Se conserva el nombre de los compuestos específicos de cada coche. Un guion indica que el juego no proporciona la edad en vueltas. El desgaste y los kilómetros virtuales no permiten determinarla de forma fiable.
- Si ACTiming deja de publicar o los datos corresponden a otra sesión o circuito, solo se muestran los campos disponibles de tu coche.

## Captura y rendimiento

`capture.py` lee la fuente a 100 Hz y entrega las muestras en orden al procesador de sesiones. Otro hilo escribe el diario. Tanto el escritorio como el servidor consultan las muestras nuevas sin esperar al disco. La fuente real y el simulador implementan la misma interfaz.

Durante una grabación, conserva juntos `laps.json` y `laps.samples.jsonl`. El diario incluye las muestras, los cambios de vuelta y las correcciones de tiempo que aún no se han consolidado en el JSON. Al cerrar normalmente, la aplicación vacía las colas y reemplaza el JSON de forma atómica. Para copiar una sesión en un único fichero, espera al cierre.

Las gráficas usan los datos originales para el zoom y la comparación. Cuando hay más muestras de las que caben en pantalla, la representación conserva los extremos por columna y los cambios de marcha. La API completa sigue disponible en `/api/laps/{id}`.

Consulta las [mediciones y pruebas de rendimiento](PERFORMANCE.md) para reproducir la comparación.

