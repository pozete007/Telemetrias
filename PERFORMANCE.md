# Rendimiento de AC Telemetry

Mediciones locales en Windows, con Python 3.12.1, Tk y Chrome 159 sin interfaz. Se comparó el código que había en el directorio de trabajo antes de la intervención con la versión optimizada, incluidas las modificaciones locales previas. Los casos usan datos simulados y directorios temporales. Las cifras dependen del equipo y de la carga.

## Resultados

| Operación | Antes | Después |
|---|---:|---:|
| Escritorio, refresco en vivo | 162,24 ms | 1,98 ms |
| Escritorio, primer dibujo con cuatro vueltas | 665,57 ms | 114,29 ms |
| Escritorio, refresco sin cambios de esas vueltas | 661,09 ms | 0,88 ms |
| Escritorio, zoom de cuatro vueltas | 119,94 ms | 26,20 ms |
| Escritorio, clasificación con cambio de título | 8,04 ms | 0,15 ms |
| Escritorio, pico de memoria del proceso en la prueba gráfica | 138,6 MiB | 111,5 MiB |
| Chrome, refresco en vivo | 6,70–7,60 ms | 0,35–0,40 ms |
| Chrome, primer dibujo con cuatro vueltas | 60,9–76,0 ms | 43,9–45,3 ms |
| Chrome, refresco sin cambios de esas vueltas | 29,05–30,40 ms | ≤0,2 ms |
| Chrome, zoom de cuatro vueltas | 5,95–6,00 ms | 1,10 ms |
| Chrome, memoria JS usada al finalizar | 39,59–40,32 MiB | 26,55 MiB |
| Captura con escritorio, CPU de un núcleo | 17,77 % | 12,49 % |
| Captura con escritorio, pico de memoria del proceso | 73,4 MiB | 70,0 MiB |
| Captura con escritorio, lecturas por segundo | 100,17 | 100,13 |
| Persistencia directa, registrar una vuelta de 6.000 muestras | 1.964,46 ms | 1.423,98 ms |
| Consolidar 36.000 muestras al cerrar | 1.145,15 ms | 283,56 ms |
| Listar sesiones con un histórico de 36.000 muestras | 294,57 ms | 0,10 ms |

Los tiempos son medianas salvo los primeros dibujos y el cierre. La prueba gráfica usa seis canales, una ventana de 1280 × 800, 20 actualizaciones de diez muestras sobre 6.000, cuatro vueltas superpuestas de 6.000 muestras y doce pasos de zoom. Tk incluye el trabajo pendiente de dibujo con `update_idletasks`. Chrome mide el tiempo de JavaScript y las llamadas a Canvas, sin esperar a que el compositor presente el fotograma. Los rangos de Chrome corresponden a dos ejecuciones en perfiles nuevos. El primer dibujo y la navegación siguen siendo más costosos que actualizar una serie existente.

La prueba de captura usa la mediana de tres ejecuciones de cinco segundos, con el primer paquete disponible al iniciar el reloj. Esto explica los resultados ligeramente superiores a 100 Hz. La CPU se calcula con el tiempo de proceso dividido por el tiempo transcurrido. La prueba de persistencia directa usa la API síncrona de `SessionManager` para aislar el coste de disco y la lectura de metadatos. El primer listado tras la optimización tardó 6,14 ms. La caché evita releer la cabecera en los siguientes.

## Integridad y alcance

- En una hora simulada a velocidad acelerada pasaron 360.000 paquetes por las colas. Tras reabrir el fichero se verificaron los identificadores consecutivos, ambos pedales sin redondear, los 59 tiempos cerrados y la vuelta 60 en curso. En la última ejecución, grabar y cerrar llevó 12,83 s de reloj y 12,41 s de CPU. El proceso alcanzó 500,8 MiB al grabar y 643,1 MiB al reabrir y validar. La memoria crece con las muestras conservadas.
- En el recorrido integrado de Chrome por las cinco pestañas, el servidor local pasó de 88,39 a 99,90 lecturas/s y de 59,7 a 49,0 MiB de pico en una ejecución pareada. Chrome usa un reloj virtual para las acciones. La frecuencia y la memoria se midieron en el proceso Python con reloj real. Esta prueba corta incluye el arranque del navegador y la consulta de una vuelta completa.
- Se probaron un disco bloqueado, un error transitorio de escritura, el último registro truncado, la recuperación tras reemplazar el JSON, los tiempos tardíos y el cambio de sesión con escrituras pendientes. Un cierre forzado puede interrumpir muestras todavía en memoria. Una avería permanente de disco impide garantizar su persistencia.
- La fuente real se ejercitó mediante páginas de memoria de prueba. Queda por medir el comportamiento dentro de una partida real de Assetto Corsa con CSP.

## Reproducción

Ejecuta cada modo en un proceso nuevo desde la raíz del proyecto. Los modos `web` y `browser` usan Chrome. Si está instalado en otra ruta, configura la variable de entorno `CHROME`. El modo `long` necesita espacio temporal para el diario y el JSON completo.

```powershell
python -m pytest -q
python tests/benchmark_telemetry.py desktop
python tests/benchmark_telemetry.py capture
python tests/benchmark_telemetry.py disk
python tests/benchmark_telemetry.py web
python tests/benchmark_telemetry.py browser
python tests/benchmark_telemetry.py long
```
