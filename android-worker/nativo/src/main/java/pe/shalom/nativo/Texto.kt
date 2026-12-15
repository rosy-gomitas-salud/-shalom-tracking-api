package pe.shalom.nativo

import java.text.Normalizer

/** Funciones puras del registro (se prueban sin teléfono). */
object Texto {
    fun norm(s: String): String = Normalizer.normalize(s, Normalizer.Form.NFD)
        .replace(Regex("\\p{Mn}+"), "").lowercase().replace(Regex("[\\s\\p{Z}]+"), " ").trim()

    /** «DE LA CRUZ PEREZ» → paterno «DE LA CRUZ», materno «PEREZ». */
    fun apellidos(todo: String): Pair<String, String> {
        val p = todo.trim().split(Regex("\\s+"))
        var i = 0
        while (i < p.size - 1 && norm(p[i]) in setOf("de", "del", "la", "las", "los", "san", "santa")) i++
        return p.take(i + 1).joinToString(" ") to p.drop(i + 1).joinToString(" ")
    }

    /** «…N° de registro: 108066667-W7DM…» → «108066667-W7DM». */
    fun nRegistro(t: String): String? =
        Regex("(\\d{6,12})\\s*-\\s*([A-Z0-9]{4})(?![A-Za-z0-9])").find(t)?.let { "${it.groupValues[1]}-${it.groupValues[2]}" }

    /** ¿La opción de la declaración jurada corresponde al contenido pedido? */
    fun esContenido(opcion: String, pedido: String): Boolean {
        val o = norm(opcion.substringBefore("("))
        val palabras = norm(pedido.substringBefore("(")).split(Regex("[ /]+")).filter { it.length > 3 }
        return palabras.any { p -> o.split(Regex("[ /]+")).any { it == p } }
    }

    fun tarjeta(paquete: String): String {
        val p = norm(paquete)
        return if (p == "sobre" || p.startsWith("caja")) p else "caja paquete $p"
    }

    /** «caja paquete xxs 15 x 20…» es la tarjeta XXS; «…xs» o «…s» no lo son. */
    fun esTarjeta(texto: String, buscada: String): Boolean =
        Regex("(^|[^a-z])" + Regex.escape(buscada) + "(?![a-z])").containsMatchIn(norm(texto))
}
