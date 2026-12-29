# Tracker de inventario para SAIT

Monitor **de solo consulta** que lee los movimientos de inventario de SAIT casi en vivo, los reúne por producto y avisa cuando algo no cuadra. No escribe, no bloquea y no corrige nada en SAIT.

![Pantalla con datos simulados](docs/pantalla.png)

## Qué hace

- Muestra existencia, entradas y salidas por artículo, hoy o en una fecha anterior.
- Une SAIT 1 y SAIT 2 en un solo flujo por producto, ordenado por hora de captura.
- Evita restar dos veces la venta de SAIT 2 cuando entra a SAIT 1 como nota global.
- Avisa de existencias negativas, documentos posiblemente repetidos, CI iguales a un ST y notas globales que no coinciden.
- Registra la duración y los errores de cada lectura en `datos/lecturas_v2.csv`.

## Requisitos

- Windows 11 y Python 3.9 o posterior, con el comando `py`. No requiere otras bibliotecas.
- Permiso de lectura sobre `MINV.DBF` y `ARTS.DBF`.

## Ver la demostración

Abre `iniciar_demo.bat` y entra a <http://127.0.0.1:8766>. Usa datos simulados.

## Usarlo

1. Abre `iniciar.bat`. La primera vez crea `config.ini` a partir de `config.example.ini`.
2. Llena las rutas. Empieza con **copias** de los archivos.
3. Abre `iniciar.bat` otra vez y entra a <http://127.0.0.1:8765>.
4. Compara cinco artículos contra el kardex de SAIT, con la misma fecha.

Para conectarlo al sistema en uso se necesita autorización. Haz la primera carga fuera del horario de venta, porque lee los archivos completos, y usa una cuenta de solo lectura. Cambia antes el nombre de la carpeta `datos`: cada una pertenece a un solo origen.

## Cómo calcula

| Dato | Cálculo |
|---|---|
| Existencia SAIT 1 | Suma de `MINV.CANT` del almacén hasta la fecha, sin registros borrados |
| Pendiente de SAIT 2 | Venta de SAIT 2 del día − nota global del día + venta de días previos sin nota |
| Existencia estimada | Existencia SAIT 1 − pendiente de SAIT 2 |

La nota global se reconoce en SAIT 1 como documento `N` del usuario indicado en `usuario_nota`.

## Frecuencia de lectura

| Lectura | Cada cuánto | Qué lee |
|---|---|---|
| Rápida | 30 s (configurable) | Registros nuevos y los últimos 500 |
| De control | 5 min | Últimos 20,000 |
| Completa | Una vez al día | Todo `MINV` |

Si una lectura falla o tarda más de 2 s, el tracker espera más antes de la siguiente.

## Límites

- No incluye conteos físicos: detecta errores de captura, pero no confirma faltantes.
- Los avisos son puntos por revisar, no errores confirmados.
- Si un día sin nota global ya se ajustó por conteo, su pendiente puede restarse de más.
- El orden del flujo depende de que los relojes de los dos servidores coincidan.
- La pantalla solo se abre en la computadora donde corre.

## Seguridad de los datos

`.gitignore` excluye `config.ini`, la carpeta `datos` y los archivos de SAIT. Antes de cada commit revisa `git status` y nunca subas `.DBF`, reportes, respaldos ni rutas reales de la red.

## Pruebas

```
py -3 -m unittest discover -s tests -v
```

GitHub Actions las ejecuta en Windows y Linux con cada cambio.

## Estructura

| Archivo | Contenido |
|---|---|
| `tracker.py` | Lector, base propia (SQLite), consultas y servidor local |
| `pantalla.html` | Pantalla de consulta |
| `config.example.ini` | Configuración de ejemplo |
| `demo/generar_demo.py` | Generador de datos simulados |
| `tests/test_tracker.py` | Pruebas automáticas |

## Siguientes pasos

- [ ] Validar existencias contra el kardex real
- [ ] Conteos físicos de cierre, inicio del día y cambio de turno
- [ ] Consulta «como se veía entonces»
- [ ] Inicio automático y acceso con usuario desde otros equipos
