# AC Telemetry

AC Telemetry permite seguir la telemetría de **Assetto Corsa** en tiempo real y comparar vueltas guardadas. Se puede usar desde la aplicación de escritorio para Windows o desde el navegador.

[Arranque rápido](#arranque-rápido) · [Configurar ACTiming](#tiempos) · [Captura y rendimiento](#captura-y-rendimiento)

## Capturas de pantalla

Las cuatro primeras capturas del panel web usan datos reales de una sesión guardada en **Silverstone GP** con un **McLaren 650S GT3**. La clasificación de pilotos utiliza el modo de demostración. Pulsa cualquier imagen para verla a 1920 × 1080.

### En vivo

Las seis gráficas muestran velocidad, giro del volante, acelerador, freno, régimen del motor y marcha en función de la distancia recorrida. La captura reproduce las 16.277 muestras de la segunda vuelta, justo antes de cruzar la meta.

![Panel en vivo al final de la segunda vuelta con los seis canales de telemetría](docs/screenshots/en-vivo.png)

### Análisis

El selector lateral permite superponer vueltas y consultar sus tiempos. La vuelta 3, en rosa, fue **9,135 segundos** más rápida que la vuelta 2, en azul. El zoom sincronizado permite comparar las frenadas y los cambios de marcha en el mismo tramo.

![Comparación en Silverstone de la vuelta 3 en 02:34.082 y la vuelta 2 en 02:43.217, con ambas seleccionadas en el panel lateral](docs/screenshots/analisis.png)

### Track Map

El punto rojo indica la posición registrada del coche durante la tercera vuelta. La aplicación sitúa el vehículo sobre el mapa original de la variante GP de Silverstone.

![Trazado completo de Silverstone GP con la posición del McLaren marcada en rojo](docs/screenshots/track-map.png)

### Neumáticos

El monitor muestra la temperatura de cada neumático y los intervalos de color para el compuesto montado. En esta muestra, el trasero izquierdo alcanza 115,7 °C y aparece en rojo, mientras que el derecho está en la zona óptima a 94,4 °C.

![Monitor de neumáticos Slick Medium con los delanteros en azul y los traseros en rojo y verde](docs/screenshots/neumaticos.png)

### Tiempos y clasificación

La tabla reúne los tres sectores, la última vuelta, la mejor marca, las diferencias con el líder y con el piloto anterior, el compuesto y su edad en vueltas. Como las sesiones guardadas solo contienen datos del coche propio, esta captura usa `--simulate` para mostrar una carrera en Monza con diez pilotos ficticios.

![Clasificación de demostración con diez pilotos en Monza, tiempos por sector, diferencias y compuestos](docs/screenshots/tiempos.png)

## Arranque rápido

Requiere Python 3.11 o posterior.

```powershell
python -m pip install -e .
python -m ac_telemetry --simulate
```

Se abrirá la aplicación de escritorio. Para usar el dashboard web opcional: `python -m ac_telemetry --simulate --web`.

Con Assetto Corsa abierto y el plugin de memoria compartida activo, la aplicación lee la telemetría de `Local\\acpmf_physics` en Windows.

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

