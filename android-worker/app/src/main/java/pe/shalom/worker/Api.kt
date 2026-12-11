package pe.shalom.worker

import android.os.Build
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Cliente HTTP mínimo para la API en Render (sin librerías externas). */
class Api(baseUrl: String, private val clave: String) {

    private val base = baseUrl.trim().trimEnd('/')
    private val info = "${Build.MANUFACTURER} ${Build.MODEL} · Android ${Build.VERSION.RELEASE} · app ${BuildInfo.VERSION}"

    private fun abrir(ruta: String, lecturaMs: Int): HttpURLConnection =
        (URL(base + ruta).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15_000
            readTimeout = lecturaMs
            setRequestProperty("X-Worker-Key", clave)
            setRequestProperty("X-Worker-Info", info)
            setRequestProperty("Accept", "application/json")
        }

    /** Long-polling: devuelve la próxima tarea o null si no hay ninguna. */
    @Throws(IOException::class)
    fun siguienteTarea(esperaS: Int = 25): JSONObject? {
        val c = abrir("/api/v1/worker/tarea?espera=$esperaS", (esperaS + 20) * 1000)
        try {
            return when (val code = c.responseCode) {
                200 -> JSONObject(c.inputStream.bufferedReader().use { it.readText() })
                204 -> null
                401 -> throw IOException("Clave de worker incorrecta (401)")
                503 -> throw IOException("El servidor no tiene WORKER_KEY (503)")
                else -> throw IOException("La API respondió HTTP $code")
            }
        } finally {
            c.disconnect()
        }
    }

    @Throws(IOException::class)
    fun enviarResultado(cuerpo: JSONObject) {
        val c = abrir("/api/v1/worker/resultado", 30_000)
        try {
            c.requestMethod = "POST"
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            c.outputStream.use { it.write(cuerpo.toString().toByteArray(Charsets.UTF_8)) }
            val code = c.responseCode
            if (code !in 200..299) throw IOException("Resultado rechazado: HTTP $code")
        } finally {
            c.disconnect()
        }
    }
}

object BuildInfo {
    const val VERSION = "1.0.0"
}
