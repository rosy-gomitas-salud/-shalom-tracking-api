package pe.shalom.worker

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.graphics.Color
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.coroutines.resume

class MainActivity : Activity() {

    companion object {
        const val API_DEFECTO = "https://shalom-tracking-api-free.onrender.com"
        const val RASTREO_DEFECTO = "https://shalom.com.pe/rastrea"
        const val LOGIN_DEFECTO = "https://shalom.com.pe/rastrea/login"
        const val REGISTRO_DEFECTO = "https://pro.shalom.pe/registroindividual"
    }

    private lateinit var prefs: SharedPreferences
    private lateinit var web: WebView
    private lateinit var lblEstado: TextView
    private lateinit var lblDetalle: TextView
    private lateinit var btnPausa: Button

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var bucle: Job? = null
    private var pausado = false
    private var hechas = 0
    private var fallidas = 0
    private var ultimo = "—"
    private var cargaPendiente: CompletableDeferred<String>? = null
    private var hookNativo = false
    private var ultimoLogin = 0L

    // ------------------------------------------------------------------ ciclo de vida
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        prefs = getSharedPreferences("worker", MODE_PRIVATE)
        construirUi()
        configurarWebView()
        mantenerActiva()
        if (clave().isBlank()) mostrarAjustes() else iniciar()
    }

    private fun mantenerActiva() {
        try {
            if (android.os.Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED)
                requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 1)
            val i = android.content.Intent(this, KeepAliveService::class.java)
            if (android.os.Build.VERSION.SDK_INT >= 26) startForegroundService(i) else startService(i)
            val pm = getSystemService(POWER_SERVICE) as android.os.PowerManager
            if (!pm.isIgnoringBatteryOptimizations(packageName) && !prefs.getBoolean("bateria_pedida", false)) {
                prefs.edit().putBoolean("bateria_pedida", true).apply()
                startActivity(
                    android.content.Intent(
                        android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        android.net.Uri.parse("package:$packageName")
                    )
                )
            }
        } catch (e: Exception) {
            // si el sistema lo rechaza, la app sigue funcionando en primer plano
        }
    }

    override fun onDestroy() {
        stopService(android.content.Intent(this, KeepAliveService::class.java))
        scope.cancel()
        web.destroy()
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else moveTaskToBack(true)
    }

    // ------------------------------------------------------------------ preferencias
    private fun pref(k: String, d: String = "") = prefs.getString(k, d)?.trim().orEmpty().ifBlank { d }
    private fun apiUrl() = pref("api", API_DEFECTO)
    private fun clave() = pref("clave")
    private fun urlRastreo() = pref("rastreo", RASTREO_DEFECTO)
    private fun urlLogin() = pref("login", LOGIN_DEFECTO)
    private fun urlRegistro() = pref("registro", REGISTRO_DEFECTO)
    private fun email() = pref("email")
    private fun password() = pref("password")

    // ------------------------------------------------------------------ interfaz
    private fun construirUi() {
        val raiz = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val barra = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(12), dp(10), dp(8), dp(8))
            setBackgroundColor(Color.parseColor("#F0F3F9"))
        }
        val textos = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        lblEstado = TextView(this).apply { textSize = 15f; setTextColor(Color.parseColor("#121826")) }
        lblDetalle = TextView(this).apply { textSize = 12f; setTextColor(Color.parseColor("#5D6678")) }
        textos.addView(lblEstado)
        textos.addView(lblDetalle)
        btnPausa = Button(this).apply { text = "Pausar"; setOnClickListener { alternarPausa() } }
        val btnAjustes = Button(this).apply { text = "Ajustes"; setOnClickListener { mostrarAjustes() } }
        barra.addView(textos, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        barra.addView(btnPausa)
        barra.addView(btnAjustes)
        web = WebView(this)
        raiz.addView(barra, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        raiz.addView(web, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        setContentView(raiz)
        estado("Iniciando…", color = "#5D6678")
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun estado(texto: String, color: String = "#121826") {
        lblEstado.text = texto
        lblEstado.setTextColor(Color.parseColor(color))
        val hora = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        lblDetalle.text = "Hechas $hechas · Fallidas $fallidas · Último: $ultimo · $hora"
    }

    private fun alternarPausa() {
        pausado = !pausado
        btnPausa.text = if (pausado) "Reanudar" else "Pausar"
        if (pausado) estado("⏸ En pausa: puedes usar la web manualmente", "#A35F00")
        else estado("● Conectando con la API…", "#2457D6")
    }

    private fun mostrarAjustes() {
        val caja = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(20), dp(8), dp(20), 0) }
        fun campo(etiqueta: String, valor: String, tipo: Int = InputType.TYPE_CLASS_TEXT): EditText {
            caja.addView(TextView(this).apply { text = etiqueta; textSize = 12f; setPadding(0, dp(10), 0, 0) })
            return EditText(this).apply { setText(valor); inputType = tipo; setSingleLine(); caja.addView(this) }
        }
        val eApi = campo("URL de la API", apiUrl(), InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val eClave = campo("Clave del worker (WORKER_KEY)", clave())
        val eEmail = campo("Correo de Shalom Pro", email(), InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS)
        val ePass = campo("Contraseña de Shalom Pro", password(), InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        val eRastreo = campo("URL de rastreo", urlRastreo(), InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val eLogin = campo("URL de login", urlLogin(), InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val eRegistro = campo("URL de registro de envíos", urlRegistro(), InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        AlertDialog.Builder(this)
            .setTitle("Ajustes del worker")
            .setView(ScrollView(this).apply { addView(caja) })
            .setPositiveButton("Guardar") { _, _ ->
                prefs.edit()
                    .putString("api", eApi.text.toString().trim())
                    .putString("clave", eClave.text.toString().trim())
                    .putString("email", eEmail.text.toString().trim())
                    .putString("password", ePass.text.toString())
                    .putString("rastreo", eRastreo.text.toString().trim())
                    .putString("login", eLogin.text.toString().trim())
                    .putString("registro", eRegistro.text.toString().trim())
                    .apply()
                iniciar()
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    // ------------------------------------------------------------------ WebView
    @SuppressLint("SetJavaScriptEnabled")
    private fun configurarWebView() {
        with(web.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            loadsImagesAutomatically = true
            mediaPlaybackRequiresUserGesture = true
            // Quita la marca "; wv" para presentarse como Chrome normal
            userAgentString = userAgentString.replace("; wv", "")
        }
        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true)
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            WebViewCompat.addDocumentStartJavaScript(web, Scripts.HOOK, setOf("*"))
            hookNativo = true
        }
        web.webChromeClient = WebChromeClient()
        web.webViewClient = object : WebViewClient() {
            override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
                if (!hookNativo) view.evaluateJavascript(Scripts.HOOK, null)
            }

            override fun onPageFinished(view: WebView, url: String) {
                if (!hookNativo) view.evaluateJavascript(Scripts.HOOK, null)
                CookieManager.getInstance().flush()
                cargaPendiente?.complete(url)
            }
        }
    }

    private suspend fun cargar(url: String) {
        val d = CompletableDeferred<String>()
        cargaPendiente = d
        web.loadUrl(url)
        withTimeoutOrNull(35_000) { d.await() }
        cargaPendiente = null
    }

    private suspend fun evaluar(js: String): JSONObject = suspendCancellableCoroutine { cont ->
        web.evaluateJavascript(js) { raw ->
            val obj = try {
                if (raw == null || raw == "null") JSONObject() else JSONObject(raw)
            } catch (e: Exception) {
                JSONObject().put("raw", raw)
            }
            if (cont.isActive) cont.resume(obj)
        }
    }

    // ------------------------------------------------------------------ bucle principal
    private fun iniciar() {
        bucle?.cancel()
        if (clave().isBlank()) {
            estado("Falta la clave del worker: toca Ajustes", "#C0262D")
            return
        }
        val api = Api(apiUrl(), clave())
        bucle = scope.launch {
            cargar(urlRastreo())
            if (pideLogin()) iniciarSesion()
            while (isActive) {
                if (pausado) { delay(2000); continue }
                estado("● Esperando pedidos", "#13804B")
                var tarea: JSONObject? = null
                try {
                    tarea = withContext(Dispatchers.IO) { api.siguienteTarea() }
                } catch (e: Exception) {
                    if (!isActive) break
                    estado("✕ Sin conexión con la API: ${e.message}", "#C0262D")
                    delay(5000)
                }
                if (tarea != null) procesar(api, tarea)
            }
        }
    }

    private suspend fun procesar(api: Api, tarea: JSONObject) {
        when (tarea.optString("tipo")) {
            "registro", "inspeccionar" -> { procesarGenerica(api, tarea); return }
        }
        val id = tarea.getString("id")
        val numero = tarea.getString("numero")
        val codigo = tarea.getString("codigo")
        val limite = tarea.optLong("timeout_s", 70).coerceIn(20, 120) * 1000 - 5000
        estado("⟳ Rastreando orden …${numero.takeLast(3)}", "#2457D6")
        val respuesta = JSONObject().put("id", id)
        try {
            val datos = withTimeout(limite) { buscar(numero, codigo) }
            respuesta.put("ok", true).put("datos", datos)
            hechas++
            ultimo = "…${numero.takeLast(3)} ✓"
        } catch (e: TimeoutCancellationException) {
            fallidas++
            ultimo = "…${numero.takeLast(3)} tiempo agotado"
            respuesta.put("ok", false).put("error", "Tiempo agotado en el teléfono (${limite / 1000} s)")
        } catch (e: Exception) {
            fallidas++
            ultimo = "…${numero.takeLast(3)} ✕"
            respuesta.put("ok", false).put("error", e.message ?: e.javaClass.simpleName)
        }
        try {
            withContext(Dispatchers.IO) { api.enviarResultado(respuesta) }
        } catch (e: Exception) {
            estado("✕ No se pudo entregar el resultado: ${e.message}", "#C0262D")
            delay(3000)
        }
    }

    private suspend fun pideLogin(): Boolean = evaluar(Scripts.PIDE_LOGIN).optBoolean("login")

    private suspend fun iniciarSesion(): Boolean {
        if (email().isBlank() || password().isBlank()) return false
        estado("🔑 Iniciando sesión en Shalom Pro", "#2457D6")
        if (!pideLogin()) {
            cargar(urlLogin())
            delay(2000)
        }
        val r = evaluar(Scripts.login(email(), password()))
        if (r.optString("estado") != "enviado") return false
        for (i in 0 until 20) {
            delay(1000)
            val s = evaluar(Scripts.ESTADO)
            if (s.optInt("logins") > 0 && !pideLogin()) break
            if (!pideLogin() && i > 3) break
        }
        delay(1500)
        return !pideLogin()
    }

    /** Ejecuta una búsqueda en la web real de Shalom y devuelve los datos crudos capturados. */
    private suspend fun buscar(numero: String, codigo: String): JSONObject {
        // Sesión de Shalom Pro: sin ella Shalom oculta agencias y detalles. Se renueva cada 25 min.
        if (email().isNotBlank() && password().isNotBlank() &&
            System.currentTimeMillis() - ultimoLogin > 25 * 60 * 1000L) {
            cargar(urlLogin())
            delay(2500)
            if (pideLogin()) iniciarSesion()
            ultimoLogin = System.currentTimeMillis()
        }
        cargar(urlRastreo())
        delay(2500) // reCAPTCHA v3 necesita cargar antes de buscar
        if (pideLogin()) {
            if (!iniciarSesion()) throw Exception("Shalom pide iniciar sesión y no se pudo (revisa correo y contraseña)")
            cargar(urlRastreo())
            delay(2500)
        }
        var r = evaluar(Scripts.buscar(numero, codigo))
        if (r.optString("estado") == "sin_formulario") {
            cargar(urlRastreo())
            delay(4000)
            r = evaluar(Scripts.buscar(numero, codigo))
        }
        when (r.optString("estado")) {
            "enviado" -> Unit
            "sin_boton" -> throw Exception("No se encontró el botón Buscar en ${r.optString("url")}")
            else -> throw Exception("No se encontró el formulario de rastreo en ${r.optString("url")}")
        }
        var vista = false
        for (i in 0 until 45) {
            delay(1000)
            val s = evaluar(Scripts.ESTADO)
            if (s.optInt("busquedas") > 0) { vista = true; break }
            if (i > 6 && s.optInt("capturas") > 0) break
        }
        delay(2000) // deja que la página descifre y pinte el resultado
        return evaluar(Scripts.RECOLECTAR).put("busqueda_vista", vista).put("hook_nativo", hookNativo)
    }

    // ------------------------------------------------------------------ registro de envíos
    private class Falla(val fase: String, mensaje: String) : Exception(mensaje)

    private var regEnviado = false
    private var regFase = "inicio"
    private var regCampos = JSONObject()

    private suspend fun procesarGenerica(api: Api, tarea: JSONObject) {
        val id = tarea.getString("id")
        val tipo = tarea.getString("tipo")
        val limite = tarea.optLong("timeout_s", 120).coerceIn(30, 180) * 1000 - 5000
        estado(if (tipo == "registro") "✎ Registrando envío …${tarea.optString("dni").takeLast(3)}" else "🔍 Inspeccionando formulario", "#2457D6")
        regEnviado = false
        regFase = "inicio"
        regCampos = JSONObject()
        val respuesta = JSONObject().put("id", id).put("tipo", tipo)
        try {
            val datos = withTimeout(limite) { if (tipo == "registro") registrar(tarea) else inspeccionar(tarea) }
            respuesta.put("ok", true).put("datos", datos)
            hechas++
            ultimo = if (tipo == "registro") "reg …${tarea.optString("dni").takeLast(3)} ✓" else "inspección ✓"
        } catch (e: Exception) {
            fallidas++
            ultimo = "$tipo ✕"
            val msg = when (e) {
                is TimeoutCancellationException -> "Tiempo agotado en el teléfono (${limite / 1000} s)"
                else -> e.message ?: e.javaClass.simpleName
            }
            val pantalla = try {
                evaluar("(function () { return {url: location.href, texto: (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').slice(0, 700)}; })()")
            } catch (x: Exception) { JSONObject() }
            respuesta.put("ok", false).put("error", msg).put(
                "datos",
                JSONObject().put("enviado", regEnviado)
                    .put("fase", if (e is Falla) e.fase else regFase)
                    .put("campos", regCampos)
                    .put("pantalla", pantalla)
            )
        }
        try {
            withContext(Dispatchers.IO) { api.enviarResultado(respuesta) }
        } catch (e: Exception) {
            estado("✕ No se pudo entregar el resultado: ${e.message}", "#C0262D")
            delay(3000)
        }
    }

    /** Abre la página y, si pide iniciar sesión, entra con la cuenta guardada. */
    private suspend fun abrirConSesion(url: String) {
        cargar(url)
        delay(3000)
        if (pideLogin()) {
            if (!iniciarSesion()) throw Falla("sesion", "Shalom Pro pide iniciar sesión y no se pudo (revisa correo y contraseña)")
            ultimoLogin = System.currentTimeMillis()
            cargar(url)
            delay(3000)
            if (pideLogin()) throw Falla("sesion", "Sigue pidiendo iniciar sesión")
        }
    }

    /** Cierra los anuncios emergentes de Shalom Pro (hasta 3 seguidos). */
    private suspend fun cerrarAnuncios() {
        repeat(3) {
            val r = try { evaluar(Scripts.CERRAR_ANUNCIOS) } catch (e: Exception) { return }
            if (r.optInt("cerrados") == 0) return
            delay(1000)
        }
    }

    private suspend fun inspeccionar(t: JSONObject): JSONObject {
        regFase = "abrir"
        abrirConSesion(t.optString("url_registro").ifBlank { urlRegistro() })
        delay(4000)
        val pasos = JSONArray()
        val clics = t.optString("clic").split("|").map { it.trim() }.filter { it.isNotEmpty() && it != "null" }
        for (c in clics) {
            cerrarAnuncios()
            val r = evaluar(Scripts.clicTexto(c))
            pasos.put(JSONObject().put("clic", c).put("resultado", r.optString("estado")).put("detalle", r))
            delay(4500)
        }
        return evaluar(Scripts.INSPECCIONAR).put("pasos", pasos)
    }

    private fun hoy(): String = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())

    private fun huellasHoy(): Set<String> =
        (prefs.getStringSet("huellas", emptySet()) ?: emptySet()).filter { it.startsWith(hoy()) }.toSet()

    private fun guardarHuella(h: String) {
        prefs.edit().putStringSet("huellas", huellasHoy() + h).commit()
    }

    private fun norm(s: String): String =
        java.text.Normalizer.normalize(s, java.text.Normalizer.Form.NFD)
            .replace(Regex("\\p{M}+"), "").lowercase().replace(Regex("\\s+"), " ").trim()

    private fun compatible(leido: String, esperado: String): Boolean {
        val l = norm(leido)
        val e = norm(esperado)
        if (l.isEmpty()) return false
        if (!l.contains('*')) return l == e || (e.isNotEmpty() && (l.contains(e) || e.contains(l)))
        // dato enmascarado por Shalom (MAR*****, ******786): solo se comparan las partes visibles
        return e.startsWith(l.substringBefore('*')) && e.endsWith(l.substringAfterLast('*'))
    }

    private suspend fun esperarPaso(esperado: String, segundos: Int = 20) {
        var ultimo = ""
        for (i in 0 until segundos * 2) {
            ultimo = try { evaluar(Scripts.WIZ_PASO).optString("paso") } catch (e: Exception) { "" }
            if (ultimo == esperado) return
            cerrarAnuncios()
            delay(500)
        }
        throw Falla(esperado, "Esperaba la pantalla «$esperado» y estoy en «$ultimo».")
    }

    private suspend fun pulsar(texto: String, fase: String) {
        cerrarAnuncios()
        val r = evaluar(Scripts.clicTexto(texto))
        if (r.optString("estado") != "pulsado") throw Falla(fase, "No encontré el botón «$texto».")
    }

    /** Selector con buscador de Shalom Pro (Origen / Destino): abrir, escribir, elegir y comprobar. */
    private suspend fun elegirAgencia(rotulo: String, valor: String) {
        var abierto = false
        for (nivel in 0..3) {
            val a = evaluar(Scripts.wizCombo(rotulo, nivel))
            if (a.optString("estado") != "ok") {
                if (nivel == 0) throw Falla("ruta", "No encontré el selector «$rotulo».")
                break
            }
            delay(1000)
            if (evaluar(Scripts.wizBuscador(rotulo)).optBoolean("presente")) { abierto = true; break }
        }
        if (!abierto) throw Falla("ruta", "Toqué «$rotulo» pero no se abrió el buscador de agencias.")
        val w = evaluar(Scripts.wizEscribir(rotulo, valor))
        if (w.optString("estado") != "ok") throw Falla("ruta", "No pude escribir en el buscador de $rotulo.")
        // La lista de Shalom tarda en aparecer tras escribir: reintenta hasta ~15 s.
        var o = JSONObject().put("estado", "sin_opcion")
        for (i in 0 until 12) {
            delay(1300)
            o = evaluar(Scripts.regElegir(valor))
            if (o.optString("estado") == "elegida") break
        }
        if (o.optString("estado") != "elegida") {
            val sondeo = try { evaluar(Scripts.wizSondeo(valor)).toString().take(900) } catch (e: Exception) { "?" }
            throw Falla("ruta", "No apareció «$valor» en $rotulo. Opciones vistas: ${o.optJSONArray("opciones")} · Sondeo: $sondeo")
        }
        if (!o.optBoolean("exacta"))
            throw Falla("ruta", "No hay una opción exacta para «$valor» en $rotulo; la más parecida era «${o.optString("texto")}». Nada se envió.")
        regCampos.put(rotulo.lowercase(), JSONObject().put("elegida", o.optString("texto")))
        delay(900)
    }

    private suspend fun llenarCampo(rol: String, valor: String, fase: String): JSONObject {
        val r = evaluar(Scripts.regCampo(rol, valor, true))
        when (r.optString("estado")) {
            "no_campo" -> throw Falla(fase, "No encontré el campo «$rol».")
            "sin_opcion" -> throw Falla(fase, "No hay una opción «$valor» en el campo $rol.")
        }
        regCampos.put(rol, r)
        return r
    }

    private suspend fun registrar(t: JSONObject): JSONObject {
        val confirmar = t.optBoolean("confirmar", false)
        val origen = t.getString("origen")
        val destino = t.getString("destino")
        val dni = t.getString("dni")
        val nombres = t.getString("nombres")
        val partes = t.getString("apellidos").trim().split(Regex("\\s+"))
        val apPat = partes.first()
        val apMat = partes.drop(1).joinToString(" ")
        val celular = t.optString("celular").let { if (it == "null") "" else it }
        val contenido = t.getString("contenido")
        val clave = t.getString("clave")
        val paquete = t.optString("paquete", "XXS").ifBlank { "XXS" }.trim()
        val huella = t.optString("huella")
        if (confirmar && huella.isNotBlank() && !t.optBoolean("forzar", false) && huellasHoy().contains(huella))
            throw Falla("duplicado", "Este teléfono ya registró este envío hoy: no se repite (nada se envió).")

        // ---- Paso 0: abrir el registro individual
        regFase = "abrir"
        abrirConSesion(t.optString("url_registro").ifBlank { urlRegistro() })
        for (c in t.optString("clic").split("|").map { it.trim() }.filter { it.isNotEmpty() && it != "null" }) {
            pulsar(c, "abrir"); delay(4500)
        }
        cerrarAnuncios()

        // ---- Paso 1: tipo de producto (tarjeta de paquete)
        regFase = "tipo"
        esperarPaso("tipo")
        val tarjeta = if (paquete.uppercase() in setOf("XXS", "XS", "S", "M", "L")) "Caja Paquete ${paquete.uppercase()}" else paquete
        pulsar(tarjeta, "tipo"); delay(900)
        pulsar("Continuar", "tipo"); delay(1500)

        // ---- Paso 2: origen y destino
        regFase = "ruta"
        esperarPaso("ruta")
        elegirAgencia("Origen", origen)
        elegirAgencia("Destino", destino)
        val tarifa = evaluar(Scripts.WIZ_TARIFA).optString("tarifa")
        regCampos.put("tarifa", tarifa)
        pulsar("Continuar", "ruta"); delay(1500)

        // ---- Paso 3: datos de quien recibe (el remitente ya viene con tu cuenta)
        regFase = "destinatario"
        esperarPaso("destinatario")
        evaluar(Scripts.setAlcance("quien recibira"))
        llenarCampo("dni", dni, "destinatario")
        delay(2600)   // Shalom puede autocompletar el contacto por DNI (datos enmascarados y bloqueados)
        val pedidos = mutableListOf("nombres" to nombres, "apellidoP" to apPat)
        if (apMat.isNotBlank()) pedidos.add("apellidoM" to apMat)
        if (celular.isNotBlank()) pedidos.add("celular" to celular)
        for ((rol, valor) in pedidos) {
            val r = llenarCampo(rol, valor, "destinatario")
            if (r.optString("estado") == "solo_lectura" && !compatible(r.optString("leido"), valor))
                throw Falla("destinatario", "El DNI ya existe con otro $rol: «${r.optString("leido")}» (no coincide con «$valor»). Revisa el contacto; nada se envió.")
        }
        delay(600)
        val leido = evaluar(Scripts.regLeer(origen)).optJSONObject("campos") ?: JSONObject()
        val faltan = mutableListOf<String>()
        for ((rol, valor) in listOf("dni" to dni) + pedidos) {
            val v = leido.optJSONObject(rol)?.optString("valor") ?: ""
            if (!compatible(v, valor)) faltan.add("$rol: leí «$v» y esperaba «$valor»")
        }
        if (celular.isBlank() && (leido.optJSONObject("celular")?.optString("valor") ?: "").isBlank())
            faltan.add("celular: no lo indicaste y el contacto no lo trae")
        regCampos.put("lectura_destinatario", leido)
        if (faltan.isNotEmpty()) throw Falla("verificacion", "El formulario no quedó como se pidió → " + faltan.joinToString("; "))
        evaluar(Scripts.setAlcance(""))
        pulsar("Continuar", "destinatario"); delay(1500)

        // ---- Paso 4: declaración jurada y clave de seguridad
        regFase = "declaracion"
        esperarPaso("declaracion")
        val rc = evaluar(Scripts.regCampo("contenido", contenido, false))
        if (rc.optString("estado") != "ok") throw Falla("declaracion", "No pude elegir «$contenido» en la declaración jurada (${rc.optString("estado")}).")
        regCampos.put("contenido", rc)
        delay(600)
        for (d in clave) {
            val k = evaluar(Scripts.wizTeclado(d.toString()))
            if (k.optString("estado") != "ok") throw Falla("declaracion", "No encontré la tecla «$d» del teclado de clave.")
            delay(400)
        }
        delay(400)
        val fin = evaluar(Scripts.regLeer(origen)).optJSONObject("campos") ?: JSONObject()
        val vClave = fin.optJSONObject("clave")?.optString("valor") ?: ""
        val vCont = fin.optJSONObject("contenido")?.optString("valor") ?: ""
        if (!compatible(vCont, contenido)) throw Falla("verificacion", "La declaración quedó en «$vCont» y esperaba «$contenido».")
        if (vClave.length != 4) throw Falla("verificacion", "La clave de seguridad no quedó de 4 dígitos (leí ${vClave.length}).")
        regCampos.put("lectura_final", fin)

        val datos = JSONObject().put("fase", "listo_para_enviar").put("enviado", false)
            .put("campos", regCampos).put("tarifa", tarifa)
        if (!confirmar) return datos        // MODO PRUEBA: nunca se pulsa el botón final («Continuar» de esta pantalla)

        // ---- Paso 5 (modo real): «Continuar» registra el envío
        regFase = "envio"
        cerrarAnuncios()
        val e = evaluar(Scripts.clicTexto("Continuar"))
        if (e.optString("estado") != "pulsado") throw Falla("envio", "No encontré el botón final «Continuar». Nada se envió.")
        regEnviado = true
        if (huella.isNotBlank()) guardarHuella(huella)
        datos.put("enviado", true).put("fase", "enviado")
        var res = JSONObject()
        for (i in 0 until 45) {
            delay(1000)
            if (evaluar(Scripts.WIZ_PASO).optString("paso") == "resultado") {
                delay(1200)
                res = evaluar(Scripts.regResultado(dni, celular))
                break
            }
            val er = evaluar(Scripts.regResultado(dni, celular))
            if ((er.optJSONArray("errores")?.length() ?: 0) > 0 && i > 3) { res = er; break }
        }
        datos.put("respuesta", res)
        val n = res.optString("n_registro")
        if (n.isNotBlank() && n != "null") return datos.put("n_registro", n)
        val errs = res.optJSONArray("errores")
        if (errs != null && errs.length() > 0) throw Falla("envio", "Shalom mostró un aviso tras enviar: ${errs.optString(0)}")
        return datos   // se envió pero sin número legible → el servidor lo marca como «incierto»
    }
}
