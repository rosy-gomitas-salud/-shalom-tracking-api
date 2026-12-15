package pe.shalom.nativo

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo

/** Anota cada pantalla de Shalom y cada toque mientras la persona registra a mano. No pulsa nada. */
object Grabador {
    @Volatile var activo = false
        private set
    private val texto = StringBuilder()
    private var ultima = ""
    private var pantallas = 0
    private var inicio = 0L

    fun empezar(s: ControlService) {
        if (activo) return
        synchronized(texto) { texto.setLength(0); ultima = ""; pantallas = 0; inicio = System.currentTimeMillis() }
        activo = true
        Thread {
            while (activo && ControlService.activo === s) {
                try {
                    foto(s)
                    ControlService.estado = "⏺ Grabando: $pantallas pantallas"
                    Thread.sleep(250)
                } catch (e: Exception) {
                    anotar("! ${e.javaClass.simpleName}")
                }
            }
        }.start()
    }

    fun terminar(): String {
        activo = false
        ControlService.estado = "Grabación lista: $pantallas pantallas"
        return synchronized(texto) { texto.toString() }
    }

    fun toque(n: AccessibilityNodeInfo) {
        // Los toques del teclado de la clave no se anotan
        if (!activo || n.packageName?.toString() != ControlService.SHALOM || "clave de seguridad" in Texto.norm(ultima)) return
        anotar("TOQUE ${linea(n)} | ${Rect().also(n::getBoundsInScreen).flattenToString()}")
    }

    /** Deslizamientos, escritura, foco, pulsaciones largas y ventanas, con su tiempo. */
    fun evento(e: android.view.accessibility.AccessibilityEvent) {
        if (!activo || e.packageName?.toString() != ControlService.SHALOM) return
        val n = e.source
        val donde = n?.let { val r = Rect().also(it::getBoundsInScreen); "${r.centerX()},${r.centerY()}" } ?: "?"
        val tipo = when (e.eventType) {
            android.view.accessibility.AccessibilityEvent.TYPE_VIEW_SCROLLED -> "DESLIZAR $donde dx=${e.scrollDeltaX} dy=${e.scrollDeltaY} x=${e.scrollX} y=${e.scrollY}"
            android.view.accessibility.AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED -> "ESCRIBIR $donde largo=${e.text.joinToString("").length}"
            android.view.accessibility.AccessibilityEvent.TYPE_VIEW_FOCUSED -> "FOCO $donde"
            android.view.accessibility.AccessibilityEvent.TYPE_VIEW_LONG_CLICKED -> "TOQUE_LARGO $donde"
            android.view.accessibility.AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED -> "VENTANA ${e.className}"
            else -> return
        }
        anotar(tipo)
    }

    private fun foto(s: ControlService) {
        val lineas = s.nodos()
            .filter { it.isClickable || it.isEditable || it.contentDescription != null || it.text != null }
            .joinToString("\n") { linea(it) }
        synchronized(texto) {
            if (lineas.isBlank() || lineas == ultima) return
            ultima = lineas
            pantallas++
            anotar("=== PANTALLA $pantallas\n$lineas")
        }
    }

    /** Clase, centro en % de pantalla, marcas y texto (sin números largos ni lo escrito en campos). */
    private fun linea(n: AccessibilityNodeInfo): String {
        val r = Rect().also(n::getBoundsInScreen)
        val editable = n.isEditable || n.className?.toString()?.endsWith("EditText") == true
        val t = if (editable) (if (n.text.isNullOrBlank()) "" else "<campo lleno>") + (n.hintText?.let { " pista=$it" } ?: "")
        else listOfNotNull(n.contentDescription, n.text).joinToString(" / ")
        val marcas = (if (n.isClickable) "C" else "") + (if (editable) "E" else "")
        return "${n.className?.toString()?.substringAfterLast('.')} ${r.centerX()},${r.centerY()} $marcas " +
            t.replace('\n', ' ').replace(Regex("\\d{4,}"), "####").take(90)
    }

    private fun anotar(s: String) {
        synchronized(texto) { if (texto.length < 120_000) texto.append('[').append(System.currentTimeMillis() - inicio).append("ms] ").append(s).append('\n') }
    }
}
