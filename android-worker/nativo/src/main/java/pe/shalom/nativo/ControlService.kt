package pe.shalom.nativo

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.Rect
import android.os.Bundle
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

class ControlService : AccessibilityService() {

    private val hilo = Executors.newSingleThreadExecutor() // una tarea a la vez
    private var velo: View? = null

    override fun onServiceConnected() {
        activo = this
        // Punto invisible que mantiene la pantalla encendida mientras el servicio está activo
        val p = WindowManager.LayoutParams(
            1, 1, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON,
            PixelFormat.TRANSLUCENT,
        )
        velo = View(this).also { getSystemService(WindowManager::class.java).addView(it, p) }
        hilo.execute { bucle() }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (!Grabador.activo || event == null) return
        if (event.eventType == AccessibilityEvent.TYPE_VIEW_CLICKED) event.source?.let(Grabador::toque) else Grabador.evento(event)
    }
    override fun onInterrupt() {}

    override fun onDestroy() {
        activo = null
        velo?.let { getSystemService(WindowManager::class.java).removeView(it) }
        hilo.shutdownNow()
        super.onDestroy()
    }

    private fun prefs() = getSharedPreferences("nativo", MODE_PRIVATE)

    /** Prueba manual desde la pantalla de la app, sin usar la API. */
    fun probar(numero: String, codigo: String) {
        conectado = false // primero, para que el bucle de la API suelte el hilo
        hilo.execute { probarAhora(numero, codigo) }
    }

    private fun probarAhora(numero: String, codigo: String) {
        estado = "Probando…"
        estado = try {
            val r = rastrear(numero, codigo)
            "✓ ${r.estado}\n${r.fecha}\n${r.origen} → ${r.destino}\n${r.contenido} · ${r.pago}"
        } catch (e: Exception) {
            "✕ ${e.message}"
        }
        startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    fun atender() {
        conectado = true
        hilo.execute { bucle() }
    }

    // ------------------------------------------------------------ API (mismo protocolo que la app web)
    private fun bucle() {
        while (conectado && !Thread.currentThread().isInterrupted) {
            val clave = prefs().getString("clave", "").orEmpty()
            if (clave.isBlank()) { estado = "Falta la WORKER_KEY"; return }
            try {
                estado = "● Esperando pedidos"
                val tarea = http("GET", "/api/v1/worker/tarea?espera=20", clave, null) ?: continue
                entregar(clave, atenderTarea(JSONObject(tarea)))
            } catch (e: Exception) {
                estado = "✕ API: ${e.message}"
                try { Thread.sleep(5000) } catch (x: InterruptedException) { return }
            }
        }
    }

    private fun atenderTarea(t: JSONObject): JSONObject {
        val respuesta = JSONObject().put("id", t.getString("id"))
        val tipo = t.optString("tipo")
        if (tipo == "registro") return registrar(t)
        if (tipo.isNotEmpty()) {
            return respuesta.put("tipo", tipo).put("ok", false)
                .put("error", "Shalom Worker Nativo no admite esta tarea").put("datos", JSONObject().put("enviado", false))
        }
        val numero = t.getString("numero")
        val codigo = t.getString("codigo")
        estado = "⟳ Rastreando …${numero.takeLast(3)}"
        return try {
            val r = rastrear(numero, codigo)
            val etapas = JSONObject().put("origen", JSONObject().put("nombre", r.origen ?: ""))
                .put("destino", JSONObject().put("nombre", r.destino ?: "")).put("transito", JSONObject())
            val actual = etapas.optJSONObject(r.etapa) ?: JSONObject()
            etapas.put(r.etapa, actual.put("fecha", r.fecha ?: ""))
            val guia = JSONObject().put("numero_orden", numero).put("contenido", r.contenido ?: "")
                .put("estado_pago", r.pago ?: "")
            val capturas = JSONArray().put(JSONObject().put("data", guia))
                .put(JSONObject().put("message", r.estado).put("data", etapas))
            respuesta.put("ok", true).put("datos", JSONObject().put("capturas", capturas))
        } catch (e: NoEncontrado) {
            val capturas = JSONArray().put(JSONObject().put("message", "No se encontró el envío"))
            respuesta.put("ok", true).put("datos", JSONObject().put("capturas", capturas))
        } catch (e: Exception) {
            respuesta.put("ok", false).put("error", (e.message ?: e.javaClass.simpleName).take(300))
        }
    }

    private fun entregar(clave: String, cuerpo: JSONObject) {
        for (espera in longArrayOf(0, 2000, 5000)) {
            Thread.sleep(espera)
            try { http("POST", "/api/v1/worker/resultado", clave, cuerpo.toString()); return }
            catch (e: java.io.IOException) { estado = "✕ Reintentando entrega: ${e.message}" }
        }
    }

    private fun http(metodo: String, ruta: String, clave: String, cuerpo: String?): String? {
        val c = URL(API + ruta).openConnection() as HttpURLConnection
        try {
            c.requestMethod = metodo
            c.connectTimeout = 15_000
            c.readTimeout = 45_000
            c.setRequestProperty("X-Worker-Key", clave)
            c.setRequestProperty("X-Worker-Info", "Shalom Worker Nativo 1.1")
            if (cuerpo != null) {
                c.doOutput = true
                c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                c.outputStream.use { it.write(cuerpo.toByteArray()) }
            }
            return when (val code = c.responseCode) {
                200 -> c.inputStream.bufferedReader().use { it.readText() }
                204 -> null
                else -> throw java.io.IOException("HTTP $code")
            }
        } finally {
            c.disconnect()
        }
    }

    // ------------------------------------------------------------ control de la app Shalom
    private class NoEncontrado : Exception("Shalom no encontró ese envío")

    internal fun nodos(): List<AccessibilityNodeInfo> {
        val raiz = rootInActiveWindow ?: return emptyList()
        if (raiz.packageName?.toString() != SHALOM) return emptyList()
        val lista = ArrayList<AccessibilityNodeInfo>()
        fun bajar(n: AccessibilityNodeInfo, nivel: Int) {
            lista.add(n)
            if (nivel < 40) for (i in 0 until n.childCount) n.getChild(i)?.let { bajar(it, nivel + 1) }
        }
        bajar(raiz, 0)
        return lista
    }

    internal fun textoDe(n: AccessibilityNodeInfo) =
        listOfNotNull(n.contentDescription, n.text).joinToString("\n")

    private fun esResultado(l: List<AccessibilityNodeInfo>) = l.any { textoDe(it).contains("Desde el") }

    internal fun campos(l: List<AccessibilityNodeInfo>) =
        l.filter { it.isEditable || it.className?.toString()?.endsWith("EditText") == true }
            .sortedBy { Rect().also(it::getBoundsInScreen).top }

    private fun botonBuscar(l: List<AccessibilityNodeInfo>) =
        l.firstOrNull { textoDe(it).trim().equals("Buscar", true) }

    /** Toque en una posición relativa de la pantalla (respaldo si no hay nodo). */
    internal fun tocar(x: Float, y: Float) {
        val m = android.util.DisplayMetrics()
        @Suppress("DEPRECATION")
        getSystemService(WindowManager::class.java).defaultDisplay.getRealMetrics(m)
        tocarPixel(m.widthPixels * x, m.heightPixels * y)
    }

    private fun enFormulario(l: List<AccessibilityNodeInfo>) =
        !esResultado(l) && (botonBuscar(l) != null || campos(l).size >= 2)

    /** Sale de un resultado: flecha de arriba a la izquierda; si no responde, toque y luego "atrás". */
    private fun volverAlFormulario() {
        for (intento in 0..2) {
            val l = nodos()
            if (!esResultado(l)) return
            val pantalla = Rect().also { rootInActiveWindow?.getBoundsInScreen(it) }
            val flecha = l.firstOrNull {
                val r = Rect().also(it::getBoundsInScreen)
                it.isClickable && r.centerX() < pantalla.width() * 0.2f && r.centerY() < pantalla.height() * 0.15f
            }
            when (intento) {
                0 -> if (flecha?.performAction(AccessibilityNodeInfo.ACTION_CLICK) != true) tocar(0.08f, 0.085f)
                1 -> if (flecha != null) {
                    val r = Rect().also(flecha::getBoundsInScreen)
                    tocarPixel(r.exactCenterX(), r.exactCenterY())
                } else tocar(0.08f, 0.085f)
                else -> performGlobalAction(GLOBAL_ACTION_BACK)
            }
            Thread.sleep(1500)
        }
    }

    internal fun tocarPixel(x: Float, y: Float) {
        val camino = Path().apply { moveTo(x, y) }
        dispatchGesture(
            GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(camino, 0, 80)).build(),
            null, null,
        )
    }

    internal fun deslizarArriba() {
        val m = resources.displayMetrics
        val camino = Path().apply { moveTo(m.widthPixels * 0.5f, m.heightPixels * 0.75f); lineTo(m.widthPixels * 0.5f, m.heightPixels * 0.3f) }
        dispatchGesture(
            GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(camino, 0, 250)).build(),
            null, null,
        )
    }

    internal fun deslizar(desde: Float, hasta: Float, y: Float) {
        val m = resources.displayMetrics
        val camino = Path().apply { moveTo(m.widthPixels * desde, m.heightPixels * y); lineTo(m.widthPixels * hasta, m.heightPixels * y) }
        dispatchGesture(
            GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(camino, 0, 250)).build(),
            null, null,
        )
    }

    private fun abrirFormulario() {
        val lanzar = packageManager.getLaunchIntentForPackage(SHALOM)
            ?: throw Exception("La app Shalom no está instalada")
        startActivity(lanzar.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        repeat(40) {
            Thread.sleep(800)
            val l = nodos()
            // Solo se retrocede desde un resultado: desde el formulario se cerraría la app
            if (esResultado(l)) volverAlFormulario()
            else if (enFormulario(l)) return
            else if (enRegistro(l)) flechaAtras()
        }
        throw Exception("No llegué al formulario. Pantalla: ${resumen()}")
    }

    internal fun escribir(indice: Int, y: Float, valor: String, exacto: Boolean = true) {
        val nodo = campos(nodos()).getOrNull(indice)
        if (nodo != null) {
            nodo.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
            if (!nodo.performAction(AccessibilityNodeInfo.ACTION_CLICK)) tocar(0.5f, y)
        } else tocar(0.5f, y)
        Thread.sleep(700)
        val foco = findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: campos(nodos()).getOrNull(indice)
            ?: throw Exception("No pude enfocar el campo ${indice + 1}. Pantalla: ${resumen()}")
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, valor)
        }
        foco.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        Thread.sleep(500)
        foco.refresh()
        val esperado = valor.replace(" ", "")
        fun limpio() = foco.text?.toString().orEmpty().replace(" ", "")
        if (!limpio().equals(esperado, true)) {
            getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("v", valor))
            val todo = Bundle().apply {
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, 0)
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, limpio().length)
            }
            foco.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, todo)
            foco.performAction(AccessibilityNodeInfo.ACTION_PASTE)
            Thread.sleep(500)
            foco.refresh()
        }
        if (exacto && !limpio().equals(esperado, true)) throw Exception("El campo ${indice + 1} no aceptó el texto")
    }

    internal fun tecladoAbierto() = windows.any { it.type == AccessibilityWindowInfo.TYPE_INPUT_METHOD }

    private fun rastrear(numero: String, codigo: String): Resultado {
        abrirFormulario()
        escribir(0, 0.40f, numero)
        escribir(1, 0.48f, codigo)
        if (tecladoAbierto()) { performGlobalAction(GLOBAL_ACTION_BACK); Thread.sleep(900) }
        val buscar = botonBuscar(nodos())
        if (buscar == null || !buscar.performAction(AccessibilityNodeInfo.ACTION_CLICK)) tocar(0.40f, 0.575f)
        repeat(35) {
            Thread.sleep(1000)
            for (n in nodos()) {
                val texto = textoDe(n)
                Resultado.leer(texto, numero, codigo)?.let {
                    volverAlFormulario() // deja la app lista para la siguiente orden
                    return it
                }
                val t = texto.lowercase()
                if ("no se encontr" in t || "no existe" in t || "incorrect" in t) throw NoEncontrado()
            }
        }
        throw Exception("No apareció el resultado. Pantalla: ${resumen()}")
    }

    /** Diagnóstico corto y sin números largos. */
    internal fun resumen(): String {
        val l = nodos()
        if (l.isEmpty()) return "la app Shalom no está al frente"
        val textos = l.map(::textoDe).filter { it.isNotBlank() }.joinToString(" | ")
        return "campos=${campos(l).size}; ${textos.replace(Regex("\\d{4,}"), "####").replace('\n', ' ').take(220)}"
    }

    companion object {
        const val SHALOM = "pe.com.shalom.overskull"
        const val API = "https://shalom-tracking-api-free.onrender.com"
        @Volatile var activo: ControlService? = null
        @Volatile var conectado = false
        @Volatile var estado = "Listo"
    }
}
