package pe.shalom.inspector

import android.accessibilityservice.AccessibilityService
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.io.File

/** Solo lectura: guarda la estructura de las pantallas de apps cuyo paquete contiene "shalom". */
class InspectorService : AccessibilityService() {

    private val reloj = Handler(Looper.getMainLooper())
    private val capturar = Runnable { guardar() }

    override fun onAccessibilityEvent(event: AccessibilityEvent) {
        if (!esShalom(event.packageName?.toString())) return
        reloj.removeCallbacks(capturar)
        reloj.postDelayed(capturar, 1200) // espera a que la pantalla termine de pintarse
    }

    override fun onInterrupt() {}

    private fun esShalom(paquete: String?) =
        paquete != null && paquete.contains("shalom", true) && !paquete.startsWith("pe.shalom.")

    private fun guardar() {
        val raiz = rootInActiveWindow ?: return
        val paquete = raiz.packageName?.toString()
        if (!esShalom(paquete)) return
        val texto = StringBuilder()
        recorrer(raiz, 0, texto)
        if (texto.isEmpty()) texto.append("(la app no expone textos ni botones en esta pantalla)\n")
        val pantalla = "paquete=$paquete\n$texto"
        val archivo = File(filesDir, ARCHIVO)
        val previas = if (archivo.exists()) archivo.readText() else ""
        if (previas.contains(pantalla) || previas.length > MAXIMO) return
        archivo.appendText("=== PANTALLA ===\n$pantalla")
    }

    private fun recorrer(n: AccessibilityNodeInfo, nivel: Int, salida: StringBuilder) {
        if (nivel > 40 || salida.length > 20_000) return
        val texto = when {
            n.isPassword -> "***"
            n.isEditable -> if (n.text.isNullOrEmpty()) "" else "<escrito>"
            else -> ocultar(n.text)
        }
        val desc = ocultar(n.contentDescription)
        val id = n.viewIdResourceName?.substringAfter('/').orEmpty()
        if (texto.isNotEmpty() || desc.isNotEmpty() || id.isNotEmpty() || n.isClickable || n.isEditable) {
            val r = Rect().also { n.getBoundsInScreen(it) }
            salida.append(" ".repeat(nivel.coerceAtMost(15)))
                .append(n.className?.toString()?.substringAfterLast('.'))
            if (texto.isNotEmpty()) salida.append(" t=\"").append(texto).append('"')
            if (desc.isNotEmpty()) salida.append(" d=\"").append(desc).append('"')
            if (id.isNotEmpty()) salida.append(" id=").append(id)
            if (n.isClickable) salida.append(" [clic]")
            if (n.isEditable) salida.append(" [campo]")
            salida.append(" @").append(r.centerX()).append(',').append(r.centerY()).append('\n')
        }
        for (i in 0 until n.childCount) n.getChild(i)?.let { recorrer(it, nivel + 1, salida) }
    }

    /** Oculta correos y números de 4 o más cifras (DNI, celular, órdenes, claves). */
    private fun ocultar(valor: CharSequence?): String =
        valor?.toString().orEmpty()
            .replace(Regex("[\\w.+-]+@[\\w.-]+"), "<correo>")
            .replace(Regex("\\d{4,}")) { "#".repeat(it.value.length) }
            .replace(Regex("\\s+"), " ").trim().take(80)

    companion object {
        const val ARCHIVO = "capturas.txt"
        const val MAXIMO = 80_000
    }
}
