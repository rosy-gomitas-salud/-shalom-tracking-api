package pe.shalom.inspector

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.os.Bundle
import android.provider.Settings
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.io.File

class MainActivity : Activity() {

    private lateinit var info: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val caja = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(48, 96, 48, 48) }
        info = TextView(this).apply { textSize = 16f; setPadding(0, 0, 0, 32) }
        caja.addView(info)
        fun boton(texto: String, accion: () -> Unit) =
            caja.addView(Button(this).apply { text = texto; setOnClickListener { accion() } })
        boton("1. Activar accesibilidad") { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
        boton("2. Abrir app Shalom") { abrirShalom() }
        boton("3. Copiar capturas") { copiar() }
        boton("Borrar capturas") { archivo().delete(); actualizar() }
        setContentView(caja)
    }

    override fun onResume() {
        super.onResume()
        actualizar()
    }

    private fun archivo() = File(filesDir, InspectorService.ARCHIVO)

    private fun leer() = if (archivo().exists()) archivo().readText() else ""

    private fun actualizar() {
        val n = Regex("=== PANTALLA ===").findAll(leer()).count()
        info.text = "Pantallas capturadas: $n\n\nRecorre un rastreo en la app Shalom y vuelve aquí."
    }

    private fun abrirShalom() {
        val lanzador = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val apps = packageManager.queryIntentActivities(lanzador, 0).filter {
            val paquete = it.activityInfo.packageName
            !paquete.startsWith("pe.shalom.") &&
                (paquete.contains("shalom", true) || it.loadLabel(packageManager).contains("shalom", true))
        }
        if (apps.isEmpty()) {
            Toast.makeText(this, "No encontré la app Shalom instalada", Toast.LENGTH_LONG).show()
            return
        }
        val nombres = apps.map { "${it.loadLabel(packageManager)} (${it.activityInfo.packageName})" }
        AlertDialog.Builder(this).setTitle("¿Cuál?")
            .setItems(nombres.toTypedArray()) { _, i ->
                packageManager.getLaunchIntentForPackage(apps[i].activityInfo.packageName)?.let { startActivity(it) }
            }.show()
    }

    private fun copiar() {
        val texto = leer()
        if (texto.isEmpty()) {
            Toast.makeText(this, "Aún no hay capturas", Toast.LENGTH_SHORT).show()
            return
        }
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("capturas", texto))
        Toast.makeText(this, "Copiado. Revisa que no haya nombres antes de enviarlo.", Toast.LENGTH_LONG).show()
    }
}
