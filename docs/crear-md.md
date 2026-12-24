# Cómo crear un .md para DOC (y verlo interpretado)

Esta guía explica cómo escribir un fichero Markdown (`.md`) para que DOC lo indexe, lo encuentre bien y, al **hacer doble clic en el resultado de la búsqueda**, lo abra ya **interpretado** (títulos, listas, tablas, negritas…) con el fragmento encontrado resaltado.

## 1. Qué ocurre al hacer doble clic

1. En la interfaz web de DOC, buscas algo.
2. Haces **doble clic** en el resultado (o seleccionas y pulsas **Intro**).
3. Se abre el documento en una pestaña nueva, ya interpretado, y el navegador se desplaza al **bloque resaltado** (fondo amarillo y barra naranja a la izquierda), que es el fragmento que coincide con tu búsqueda.
4. En la cabecera hay un enlace **«ver texto plano»** que muestra el fichero tal cual está escrito, con el fragmento marcado. Otro enlace vuelve a la vista interpretada.

Los ficheros `.txt` se muestran siempre como texto plano. Los `.pdf` se abren en la página exacta. Solo los `.md` se interpretan.

## 2. Receta mínima

1. Crea un fichero con extensión **`.md`**, guardado como **UTF-8** (el predeterminado en casi todos los editores).
2. Escribe un título con `#` en la primera línea, y el contenido debajo.
3. Cópialo a la carpeta `inbox/` de DOC (normalmente `~/IA/MCP/rag/inbox/`) o súbelo desde la interfaz web (botón de subir documentos).
4. Espera a que pase a **Procesados**. Ya se puede buscar.

Ejemplo mínimo:

```markdown
# Primeros auxilios: fracturas

Ante una fractura sospechada, **no mover** al herido y avisar al 112.

## Inmovilización

- Usar una férula rígida.
- Fijar la articulación de arriba y la de abajo.
```

## 3. Qué se interpreta

| Quieres | Escribes | Resultado |
|---|---|---|
| Título | `# Título`, `## Subtítulo`… (hasta `######`) | Encabezados |
| Negrita | `**texto**` o `__texto__` | **texto** |
| Cursiva | `*texto*` o `_texto_` | *texto* |
| Tachado | `~~texto~~` | ~~texto~~ |
| Código en línea | `` `código` `` | `código` |
| Bloque de código | tres comillas invertidas antes y después | Texto monoespaciado, sin interpretar |
| Lista | `- elemento` (también `*` y `+`) | Viñetas; con 2 espacios de sangría, sublistas |
| Lista numerada | `1. elemento` | Numerada |
| Tarea | `- [ ] pendiente`, `- [x] hecho` | ☐ y ☑ |
| Cita | `> texto` | Bloque con barra lateral |
| Tabla | filas con `\|` y una fila `\|---\|---\|` | Tabla con bordes |
| Línea horizontal | `---` en una línea sola | Separador |
| Enlace | `[texto](https://…)` | Enlace que abre en pestaña nueva |

### Lo que NO se interpreta (por seguridad)

- **Imágenes** (`![texto](url)`): se muestran como `[texto]`. DOC no carga nada de internet al abrir un documento.
- **HTML dentro del .md** (`<b>`, `<script>`…): se muestra como texto, no se ejecuta.
- **Enlaces que no sean `http://`, `https://` o `mailto:`** (por ejemplo `javascript:` o rutas relativas): se muestra solo el texto.
- Notas al pie, títulos subrayados con `===`, y listas con párrafos largos separados por líneas en blanco dentro del mismo elemento: se pintan de forma simple.

## 4. Escribir para que se encuentre bien

DOC trocea cada documento en fragmentos de unos **1100 caracteres** (máximo 1800) y busca por palabras clave y por significado. Para que el resultado sea útil:

- **Los encabezados `#` cortan fragmentos y dan nombre a la sección.** Un fragmento nunca mezcla dos secciones, y el nombre de la sección ayuda a encontrarlo. Usa títulos descriptivos («Tratamiento de quemaduras leves») mejor que genéricos («Notas»).
- **Un tema por sección.** Si una sección habla de tres cosas, la búsqueda devolverá el fragmento entero y tendrás que leerlo todo.
- **Párrafos cortos** (3 a 6 líneas) separados por una línea en blanco. Un párrafo enorme se parte por la mitad sin respetar el sentido.
- **Pon el nombre completo de lo que describes** en el título y en la primera frase («Mentha piperita (menta piperita)»), no solo «la planta».
- **Tablas pequeñas.** Una tabla se trata como un bloque: si es enorme, se parte y las filas pierden su cabecera.
- **Nombre del fichero descriptivo**: `Primeros auxilios - Fracturas.md`. Sale en los resultados y la IA puede filtrar por él.
- **Un solo idioma por fichero**, si es posible. DOC detecta el idioma de cada fragmento, pero la búsqueda es más limpia así.
- **No repitas el mismo contenido en dos ficheros**: DOC detecta ficheros idénticos (mismo contenido exacto) y los marca como duplicados, pero un texto casi igual se indexa dos veces.

## 5. Cabecera opcional (transcripciones de vídeo)

Si el `.md` empieza con una cabecera entre líneas `---`, DOC la lee como metadatos y **no la indexa como texto**:

```markdown
---
title: "Título del vídeo"
channel: "Nombre del canal"
playlist: "Lista de reproducción"
published: 2026-01-19
duration: 00:18:42
video_url: "http://127.0.0.1:10005/video/ID.mp4"
source_url: "https://www.youtube.com/watch?v=ID"
language: es
---

# Título del vídeo

[00:00:11] primera frase de la transcripción
[00:01:05] segunda frase
```

- `title` pasa a ser el título del documento; `language` orienta la detección de idioma.
- Con `video_url` o `source_url`, los resultados de búsqueda traen un enlace que **abre el vídeo en el segundo exacto** del fragmento, y en la vista interpretada cada marca `[HH:MM:SS]` es un enlace que salta a ese punto del vídeo. La cabecera muestra además «▶ canal».
- Las marcas pueden ser `[HH:MM:SS]` o `[MM:SS]`. Escribe **una marca por línea** y una línea por frase.
- En estos documentos cada salto de línea se respeta (en un `.md` normal, un salto simple se une al párrafo).

## 5 bis. Páginas guardadas por un sitio espejo (mcp-web-mirror)

Si la cabecera trae **`page_url`**, el documento se trata como una página web guardada, no como un vídeo:

```markdown
---
title: "Quiénes somos"
channel: "Mi Web"
site: "ejemplo.com"
type: page
wp_id: 123
published: 2024-05-01
modified: 2024-05-02
language: es
source_url: "https://www.ejemplo.com/quienes-somos/"
home_url: "https://www.ejemplo.com/"
page_url: "http://127.0.0.1:10030/ver/ejemplo.com/123"
---
```

- **Doble clic en el resultado** → se abre `page_url`, la copia local de la página en el sitio espejo. A la derecha del resultado hay un enlace «**ver en DOC**» que abre el texto guardado en DOC con el fragmento resaltado.
- Los resultados que recibe la IA llevan `open_url` (la copia local), `source_url` (la web original) y `site`.
- **Solo se aceptan direcciones locales**: `http://127.0.0.1:…` o `http://localhost:…`. Cualquier otra se ignora y el doble clic abre la vista de DOC, porque un `.md` puede venir de fuera.
- Si hay `page_url` y `video_url` iguales, `page_url` manda y no se tratan las marcas de tiempo. Lo ideal es no escribir `video_url` en las páginas.
- La vista de DOC muestra «🌐 sitio» en la cabecera, con el enlace a la copia local.

Un `.md` sin cabecera funciona igual que cualquier otro.

## 6. Plantilla para copiar

```markdown
# Título claro del documento

Una o dos frases que resumen de qué trata.

## Primer tema

Explicación breve. Usa **negrita** para lo importante.

- Punto uno
- Punto dos

## Segundo tema

| Caso | Qué hacer |
|---|---|
| A | Hacer esto |
| B | Hacer lo otro |

> Aviso: aquí va una advertencia importante.

## Más información

[Enlace de referencia](https://example.org)
```

## 7. Comprobar que ha salido bien

1. En **Procesados** debe aparecer el fichero. Si no, mira **Fallidos**: el motivo está en el registro.
2. Busca una frase que sepas que está dentro.
3. Haz doble clic en el resultado: debe abrirse interpretado, con el bloque resaltado.
4. Si algo no se ve como esperabas, pulsa «ver texto plano» para revisar cómo está escrito.

## 8. Problemas frecuentes

| Síntoma | Causa y solución |
|---|---|
| Se ve todo como texto con `#` y `**` | La extensión no es `.md` (es `.txt`). Renombra el fichero y vuelve a subirlo. |
| Los acentos salen mal | El fichero no está en UTF-8. Guárdalo de nuevo como UTF-8. |
| Una lista sale como un párrafo | Falta la línea en blanco antes de la lista, o el guion no va seguido de un espacio (`-texto` en vez de `- texto`). |
| La tabla no se dibuja | Falta la segunda fila `\|---\|---\|` o el número de columnas no coincide. |
| Lo que cambié en el fichero no aparece | DOC indexa el contenido en el momento de la subida. Borra el documento y vuelve a copiar la versión nueva. «Re-procesar» solo vuelve a indexar la copia que ya está guardada, no lee tus cambios. |
| «Duplicado» en processed/ | Ese contenido exacto ya estaba indexado. |
| La cabecera `---` se ve como texto | Debe ser lo **primero** del fichero (sin líneas en blanco antes) y tener al menos una clave conocida (`title`, `channel`, `video_url`…). |
