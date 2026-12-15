package pe.shalom.nativo

import android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_BACK
import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONObject
import java.time.LocalDate
import java.time.ZoneId

/** Registro de un envío en la app Shalom. Solo pulsa «Crear orden de servicio» si confirmar=true. */

private class FallaRegistro(val fase: String, msg: String) : Exception(msg)

private enum class Pantalla { EXITO_DIALOGO, EXITO, DETALLE, CLAVE, COBRO, DECLARACION, DOCUMENTOS, SOBREPROTEGIDO,
    DESTINATARIO, REMITENTE, TARIFA, AVISO, BUSCADOR, RUTA, PRODUCTO, MENU, INICIO, OTRA }

private fun ControlService.hay(l: List<AccessibilityNodeInfo>, parte: String) =
    l.any { Texto.norm(textoDe(it)).contains(parte) }

private fun ControlService.nodo(l: List<AccessibilityNodeInfo>, exacto: String) =
    l.firstOrNull { Texto.norm(textoDe(it)) == exacto }

private fun caja(n: AccessibilityNodeInfo) = Rect().also(n::getBoundsInScreen)

private fun ControlService.pulsar(n: AccessibilityNodeInfo) {
    if (!n.performAction(AccessibilityNodeInfo.ACTION_CLICK)) caja(n).let { tocarPixel(it.exactCenterX(), it.exactCenterY()) }
}

private fun ControlService.boton(texto: String) {
    val n = nodo(nodos(), texto) ?: throw FallaRegistro("boton", "No encontré «$texto». Pantalla: ${resumen()}")
    pulsar(n)
}

private fun ControlService.pantalla(l: List<AccessibilityNodeInfo>): Pantalla {
    val t = Texto.norm(l.joinToString(" ") { textoDe(it) })
    return when {
        "orden de servicio registrada" in t -> Pantalla.EXITO_DIALOGO
        "registrar otro" in t || "detalle del envio" in t -> Pantalla.DETALLE
        "envio registrado" in t -> Pantalla.EXITO
        "registrado correctamente" in t || "creada correctamente" in t -> Pantalla.AVISO
        "clave de seguridad" in t -> Pantalla.CLAVE
        "cobro seguro" in t -> Pantalla.COBRO
        // La lista de contenidos abierta tapa el título, por eso también se reconoce por sus opciones
        "declaracion jurada" in t || "(uso personal)" in t -> Pantalla.DECLARACION
        "documentacion" in t -> Pantalla.DOCUMENTOS
        "sobreprotegido" in t -> Pantalla.SOBREPROTEGIDO
        "quien recibira" in t || "registrar destinatario" in t -> Pantalla.DESTINATARIO
        "quien realiza" in t || "registrar remitente" in t -> Pantalla.REMITENTE
        "de la tarifa" in t -> Pantalla.TARIFA
        "deseas enviar" in t && "tipo de producto" in t -> Pantalla.PRODUCTO
        "deseas enviar" in t -> Pantalla.RUTA
        nodo(l, "cerrar") != null && campos(l).size in 1..2 -> Pantalla.BUSCADOR
        "cerrar sesion" in t -> Pantalla.MENU
        "rastrea tu envio" in t -> Pantalla.INICIO
        else -> Pantalla.OTRA
    }
}

/** ¿Quedó la app dentro del registro? (para salir antes de rastrear) */
fun ControlService.enRegistro(l: List<AccessibilityNodeInfo>) =
    pantalla(l) !in setOf(Pantalla.INICIO, Pantalla.OTRA)

/** La app Shalom ignora a veces el «atrás» del teléfono: se toca su flecha de arriba a la izquierda. */
fun ControlService.flechaAtras() {
    // La pantalla «Envío registrado» no tiene flecha: se sale por «Ver Detalle»
    nodo(nodos(), "ver detalle")?.let { pulsar(it); return }
    val pantalla = Rect().also { rootInActiveWindow?.getBoundsInScreen(it) }
    val flecha = nodos().firstOrNull {
        val r = caja(it)
        it.isClickable && r.centerX() < pantalla.width() * 0.22f && r.centerY() < pantalla.height() * 0.15f
    }
    if (flecha != null) caja(flecha).let { tocarPixel(it.exactCenterX(), it.exactCenterY()) } else tocar(0.14f, 0.095f)
}

private fun ControlService.irAlInicio() {
    val lanzar = packageManager.getLaunchIntentForPackage(ControlService.SHALOM)
        ?: throw FallaRegistro("app", "La app Shalom no está instalada")
    startActivity(lanzar.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
    repeat(30) {
        Thread.sleep(900)
        val l = nodos()
        when (pantalla(l)) {
            // Desde «tipo de producto» ya se puede registrar (es como queda tras «Registrar otro envío»)
            Pantalla.INICIO, Pantalla.PRODUCTO -> return
            Pantalla.OTRA -> Unit // cargando
            Pantalla.EXITO_DIALOGO, Pantalla.AVISO -> nodo(l, "ok")?.let { pulsar(it) }
            else -> flechaAtras()
        }
    }
    throw FallaRegistro("inicio", "No llegué al inicio de Shalom. Pantalla: ${resumen()}")
}

/** false = la app ya salió de «tipo de producto» (cambio de pantalla): no hay nada que elegir ni pulsar. */
private fun ControlService.elegirPaquete(paquete: String, yaElegido: Boolean): Boolean {
    val buscado = Texto.tarjeta(paquete)
    val vistas = LinkedHashSet<String>()
    for (paso in 0..20) {
        val l = nodos()
        val ahora = pantalla(l)
        if (ahora != Pantalla.PRODUCTO && ahora != Pantalla.OTRA) {
            // XXS viene marcado por defecto; otro tamaño debe haberse elegido antes de salir
            if (yaElegido || buscado == Texto.tarjeta("XXS")) return false
            throw FallaRegistro("paquete", "Shalom salió de «tipo de producto» sin elegir «$paquete»")
        }
        if (l.none { Texto.norm(textoDe(it)).let { x -> "caja" in x || "sobre" in x } }) {
            Thread.sleep(900) // las tarjetas aún están cargando
            continue
        }
        val ancho = Rect().also { rootInActiveWindow?.getBoundsInScreen(it) }.width().coerceAtLeast(1)
        var centrada = false
        for (n in l) {
            val texto = Texto.norm(textoDe(n))
            if ("caja" !in texto && "sobre" !in texto) continue
            val x = caja(n).centerX() * 100 / ancho
            vistas.add("${texto.take(40)} @$x%")
            if (Texto.esTarjeta(texto, buscado) && x in 30..70) centrada = true
        }
        if (centrada) return true
        // Deslizamiento corto y lento, para avanzar de una tarjeta en una
        if (paso < 8) deslizar(0.70f, 0.30f, 0.40f) else deslizar(0.30f, 0.70f, 0.40f)
        Thread.sleep(1100)
    }
    val detalle = vistas.joinToString("; ").ifBlank { resumen() }
    throw FallaRegistro("paquete", "No encontré «$paquete». Vi: ${detalle.take(230)}")
}

private fun ControlService.elegirAgencia(campo: Int, nombre: String) {
    for (i in 0 until 8) { if (campos(nodos()).size > campo) break; Thread.sleep(700) }
    escribir(campo, if (campo == 0) 0.23f else 0.31f, nombre)
    val buscado = Texto.norm(nombre)
    repeat(10) {
        Thread.sleep(900)
        // La opción exacta (no la del cuadro de texto): distingue «OLMOS» de «OLMOS - AEREO»
        val opcion = nodos().firstOrNull {
            !it.isEditable && it.className?.toString()?.endsWith("EditText") != true &&
                Texto.norm(textoDe(it).trim().substringBefore('\n')) == buscado
        }
        if (opcion != null) { pulsar(opcion); Thread.sleep(900); return }
    }
    throw FallaRegistro("agencia", "La agencia «$nombre» no apareció en la lista")
}

private fun ControlService.valorCampo(i: Int) = campos(nodos()).getOrNull(i)?.text?.toString()?.trim().orEmpty()

private fun ControlService.destinatario(t: JSONObject) {
    val dni = t.getString("dni")
    fun textos() = nodos().filter { !it.isEditable }.map { textoDe(it).trim() }.filter { it.isNotEmpty() }.toSet()
    val antes = textos()
    escribir(0, 0.61f, dni)
    if (tecladoAbierto()) { performGlobalAction(GLOBAL_ACTION_BACK); Thread.sleep(700) }
    // Si el DNI ya existe, Shalom muestra los nombres como texto (sin campos que llenar)
    var nuevos = emptySet<String>()
    for (i in 0 until 10) {
        Thread.sleep(1000)
        val l = nodos()
        if (hay(l, "cargando")) continue
        nuevos = textos() - antes
        // Persona nueva: el campo del nombre aparece un momento después del aviso
        if (hay(l, "documento no registrado") && campos(l).size < 2) continue
        if (i >= 2 && (campos(l).size > 1 || nuevos.isNotEmpty())) break
    }
    if (valorCampo(0).let { it.isNotEmpty() && it != dni })
        throw FallaRegistro("destinatario", "El DNI en pantalla no coincide")
    val total = campos(nodos()).size
    if (total <= 1 && nuevos.isEmpty())
        throw FallaRegistro("destinatario", "Shalom no mostró los datos del destinatario. ${resumen()}")
    val nuevaPersona = hay(nodos(), "documento no registrado")
    val (paterno, materno) = Texto.apellidos(t.getString("apellidos"))
    val celular = t.optString("celular").takeIf { it != "null" }.orEmpty()
    val datos = listOf("nombre" to t.getString("nombres"), "paterno" to paterno, "materno" to materno, "celular" to celular)
    // Cada campo vacío se reconoce por su etiqueta (los apellidos van en la misma fila: el orden no es fiable)
    fun indiceVacio(etiqueta: String) = campos(nodos()).indexOfFirst {
        val texto = it.text?.toString()?.trim().orEmpty()
        val vacio = texto.isEmpty() || it.isShowingHintText || etiqueta in Texto.norm(texto)
        vacio && etiqueta in Texto.norm("${it.hintText ?: ""} $texto")
    }
    for ((etiqueta, valor) in datos) {
        if (valor.isBlank()) continue
        var i = indiceVacio(etiqueta)
        for (espera in 0 until 4) {
            if (i >= 0 || !nuevaPersona) break
            Thread.sleep(700)
            i = indiceVacio(etiqueta)
        }
        if (i < 0) {
            if (nuevaPersona && etiqueta != "celular" && etiqueta != "materno" && campos(nodos()).size < 3)
                throw FallaRegistro("destinatario", "No apareció el campo «$etiqueta». ${resumen()}")
            continue // Shalom ya lo tenía lleno
        }
        escribir(i, 0.61f, valor, exacto = false)
        if (tecladoAbierto()) { performGlobalAction(GLOBAL_ACTION_BACK); Thread.sleep(700) }
        if (indiceVacio(etiqueta) >= 0) throw FallaRegistro("destinatario", "No se llenó el campo «$etiqueta»")
    }
    boton("registrar destinatario")
    Thread.sleep(1500)
}

private fun ControlService.teclearClave(clave: String) {
    // El teclado de Shalom cambia de orden: se busca cada dígito por su texto
    for (d in clave) {
        val tecla = nodos().filter { textoDe(it).trim() == d.toString() }.maxByOrNull { caja(it).top }
            ?: throw FallaRegistro("clave", "No encontré la tecla de la clave")
        pulsar(tecla)
        Thread.sleep(350)
    }
}

fun ControlService.registrar(t: JSONObject): JSONObject {
    val confirmar = t.optBoolean("confirmar", false)
    val huella = t.optString("huella")
    val prefs = getSharedPreferences("registro", android.content.Context.MODE_PRIVATE)
    val hoy = LocalDate.now(ZoneId.of("America/Lima")).toString()
    val datos = JSONObject().put("enviado", false)
    val respuesta = JSONObject().put("id", t.getString("id")).put("tipo", "registro").put("datos", datos)
    val limite = System.currentTimeMillis() + 105_000
    try {
        if (confirmar && huella.isNotBlank() && !t.optBoolean("forzar", false) && prefs.getString(huella, "") == hoy)
            throw FallaRegistro("duplicado", "Este teléfono ya registró este envío hoy (nada se envió)")
        val origen = t.getString("origen")
        val destino = t.getString("destino")
        irAlInicio()
        var anterior = Pantalla.OTRA
        var repetidas = 0
        var paqueteElegido = false
        while (System.currentTimeMillis() < limite) {
            Thread.sleep(900)
            val l = nodos()
            val p = pantalla(l)
            repetidas = if (p == anterior) repetidas + 1 else 0
            anterior = p
            if (repetidas > 15) throw FallaRegistro(p.name.lowercase(), "La pantalla no avanza: ${resumen()}")
            ControlService.estado = "✎ Registrando: ${p.name.lowercase()}"
            when (p) {
                Pantalla.INICIO -> {
                    val ancho = Rect().also { rootInActiveWindow?.getBoundsInScreen(it) }
                    val puntos = l.firstOrNull {
                        val r = caja(it)
                        it.isClickable && r.centerX() > ancho.width() * 0.8f && r.centerY() < ancho.height() * 0.2f
                    }
                    if (puntos != null) pulsar(puntos) else tocar(0.91f, 0.138f)
                }
                Pantalla.MENU -> boton("registra")
                Pantalla.PRODUCTO -> if (elegirPaquete(t.optString("paquete", "XXS"), paqueteElegido)) {
                    paqueteElegido = true
                    boton("continuar")
                    Thread.sleep(1500) // la pantalla anterior sigue visible durante la transición
                }
                Pantalla.RUTA -> {
                    val resumenRuta = Texto.norm(l.joinToString("\n") { textoDe(it) })
                    if (l.any { Texto.norm(textoDe(it)).startsWith("cambia") }) {
                        if (Texto.norm(origen) !in resumenRuta || Texto.norm(destino) !in resumenRuta)
                            throw FallaRegistro("ruta", "La ruta en pantalla no coincide con el pedido")
                        boton("continuar")
                    } else {
                        val buscar = l.firstOrNull { "origen y destino" in Texto.norm(textoDe(it)) }
                        if (buscar != null) pulsar(buscar) else tocar(0.5f, 0.63f)
                    }
                }
                Pantalla.BUSCADOR -> { elegirAgencia(0, origen); elegirAgencia(1, destino) }
                // La tarifa tarda en cargar: se espera el precio y el botón
                Pantalla.TARIFA -> {
                    val precio = l.any { Regex("s/ ?\\d").containsMatchIn(Texto.norm(textoDe(it))) }
                    val seguir = nodo(l, "continuar")
                    if (precio && seguir != null) pulsar(seguir)
                }
                Pantalla.DOCUMENTOS -> nodo(l, "continuar")?.let { pulsar(it) }
                Pantalla.SOBREPROTEGIDO -> {
                    // Marca el círculo de «No deseo el servicio» (a la derecha de su texto)
                    nodo(l, "no deseo el servicio")?.let { etiqueta ->
                        val e = caja(etiqueta)
                        l.firstOrNull { it.isClickable && caja(it).let { c ->
                            c.centerX() > e.centerX() && kotlin.math.abs(c.centerY() - e.centerY()) < e.height() + 20 } }
                            ?.let { pulsar(it); Thread.sleep(600) }
                    }
                    boton("continuar")
                }
                Pantalla.AVISO -> boton("ok")
                Pantalla.REMITENTE -> boton("registrar remitente")
                Pantalla.DESTINATARIO -> destinatario(t)
                Pantalla.DECLARACION -> {
                    val pedido = t.getString("contenido")
                    val opciones = l.filter { "(uso personal)" in Texto.norm(textoDe(it)) }
                    val cerrado = nodo(l, "continuar") != null
                    val elegida = opciones.firstOrNull { Texto.esContenido(textoDe(it), pedido) }
                    when {
                        cerrado && elegida != null -> boton("continuar")
                        !cerrado && elegida != null -> pulsar(elegida)
                        !cerrado -> throw FallaRegistro("contenido", "No existe el contenido «$pedido» en la lista")
                        else -> pulsar(opciones.firstOrNull() ?: nodo(l, "seleccionar")
                            ?: throw FallaRegistro("contenido", "No abrí la lista de contenidos"))
                    }
                }
                Pantalla.COBRO -> boton("continuar sin el servicio")
                Pantalla.CLAVE -> {
                    teclearClave(t.getString("clave"))
                    Thread.sleep(700)
                    if (nodo(nodos(), "crear orden de servicio") == null)
                        throw FallaRegistro("clave", "No apareció «Crear orden de servicio»")
                    if (!confirmar) return respuesta.put("ok", true) // MODO PRUEBA: aquí se detiene
                    if (System.currentTimeMillis() > limite - 25_000)
                        throw FallaRegistro("tiempo", "Sin tiempo para confirmar con seguridad (nada se envió)")
                    datos.put("enviado", true)
                    prefs.edit().putString(huella, hoy).commit()
                    boton("crear orden de servicio")
                    leerRegistro(datos)
                    if (System.currentTimeMillis() < limite - 15_000) runCatching { registrarOtro() }
                    return respuesta.put("ok", true)
                }
                Pantalla.EXITO_DIALOGO, Pantalla.EXITO, Pantalla.DETALLE, Pantalla.OTRA -> Unit
            }
        }
        throw FallaRegistro("tiempo", "Tiempo agotado. ${resumen()}")
    } catch (e: Exception) {
        datos.put("fase", (e as? FallaRegistro)?.fase ?: "error")
        return respuesta.put("ok", false).put("error", (e.message ?: e.javaClass.simpleName).take(300))
    }
}

/** Cierra como a mano: «Ver Detalle», bajar y «Registrar otro envío». El registro ya está hecho. */
private fun ControlService.registrarOtro() {
    nodo(nodos(), "ver detalle")?.let { pulsar(it); Thread.sleep(1500) } ?: return
    repeat(4) {
        nodo(nodos(), "registrar otro envio")?.let { pulsar(it); return }
        deslizarArriba()
        Thread.sleep(900)
    }
}

/** Tras crear la orden: acepta el aviso y lee «N° de registro». Nunca vuelve a pulsar «Crear». */
private fun ControlService.leerRegistro(datos: JSONObject) {
    repeat(20) {
        Thread.sleep(1000)
        val l = nodos()
        nodo(l, "ok")?.let { pulsar(it) }
        Texto.nRegistro(l.joinToString(" ") { n -> textoDe(n) })?.let { numero ->
            datos.put("n_registro", numero)
            return
        }
    }
}
