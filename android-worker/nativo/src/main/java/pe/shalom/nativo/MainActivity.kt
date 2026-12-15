package pe.shalom.nativo

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.InputType
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast

class MainActivity : Activity() {

    private val reloj = Handler(Looper.getMainLooper())
    private lateinit var lbl: TextView
    private val refrescar = object : Runnable {
        override fun run() {
            lbl.text = if (ControlService.activo == null) "Accesibilidad desactivada" else ControlService.estado
            reloj.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = getSharedPreferences("nativo", MODE_PRIVATE)
        val caja = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(48, 96, 48, 48) }
        fun campo(pista: String, numerico: Boolean = false) = EditText(this).apply {
            hint = pista
            inputType = if (numerico) InputType.TYPE_CLASS_NUMBER else InputType.TYPE_CLASS_TEXT
            caja.addView(this)
        }
        fun boton(texto: String, accion: () -> Unit) =
            caja.addView(Button(this).apply { text = texto; setOnClickListener { accion() } })
        fun servicio(): ControlService? = ControlService.activo.also {
            if (it == null) Toast.makeText(this, "Primero activa la accesibilidad", Toast.LENGTH_SHORT).show()
        }

        lbl = TextView(this).apply { textSize = 17f; setPadding(0, 0, 0, 32) }
        caja.addView(lbl)
        boton("Activar accesibilidad") { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }

        val orden = campo("N° de orden", true)
        val codigo = campo("Código")
        boton("Probar un rastreo") {
            val n = orden.text.toString().trim()
            val c = codigo.text.toString().trim().uppercase()
            if (n.isNotEmpty() && c.isNotEmpty()) servicio()?.probar(n, c)
        }

        val clave = campo("WORKER_KEY (para atender la API)").apply {
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setText(prefs.getString("clave", ""))
        }
        boton("Conectar con la API") {
            prefs.edit().putString("clave", clave.text.toString().trim()).apply()
            if (!ControlService.conectado) servicio()?.atender()
        }
        boton("Desconectar") { ControlService.conectado = false; ControlService.estado = "Desconectado" }
        boton("⏺ Grabar un registro a mano") {
            servicio()?.let {
                ControlService.conectado = false // que la API no toque la pantalla mientras se graba
                Grabador.empezar(it)
                packageManager.getLaunchIntentForPackage(ControlService.SHALOM)?.let(::startActivity)
            }
        }
        boton("⏹ Terminar y copiar la grabación") {
            val grabado = Grabador.terminar()
            if (grabado.isBlank()) Toast.makeText(this, "No hay nada grabado", Toast.LENGTH_SHORT).show()
            else {
                getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("grabacion", grabado))
                startActivity(Intent.createChooser(
                    Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, grabado), "Enviar grabación"))
            }
        }
        boton("Copiar mensaje") {
            getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("estado", lbl.text))
        }
        setContentView(ScrollView(this).apply { addView(caja) })
    }

    override fun onResume() { super.onResume(); reloj.post(refrescar) }
    override fun onPause() { super.onPause(); reloj.removeCallbacks(refrescar) }
}
