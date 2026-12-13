package pe.shalom.nativo

/** Interpreta la tarjeta de resultado de la app Shalom (un solo texto con varias líneas). */
data class Resultado(
    val estado: String,
    val fecha: String?,
    val origen: String?,
    val destino: String?,
    val contenido: String?,
    val pago: String?,
) {
    /** Etapa del servidor a la que corresponde el estado. */
    val etapa: String
        get() {
            val e = estado.lowercase().replace('á', 'a')
            return when {
                "no entregado" in e -> "destino"
                "entregado" in e -> "entregado"
                "reparto" in e -> "reparto"
                "destino" in e -> "destino"
                "transito" in e -> "transito"
                "origen" in e -> "origen"
                else -> "registrado"
            }
        }

    companion object {
        /** null si el texto no es el resultado de ESTA orden (evita leer el envío anterior). */
        fun leer(tarjeta: String, numero: String, codigo: String): Resultado? {
            if (!tarjeta.contains(numero) || !tarjeta.contains(codigo, ignoreCase = true)) return null
            if (!tarjeta.contains("Desde el", ignoreCase = true)) return null
            val lineas = tarjeta.lines().map { it.trim() }.filter { it.isNotEmpty() }
            val estado = tarjeta.substringBefore(numero).replace(">", "").replace("›", "")
                .replace(Regex("\\s+"), " ").trim()
            val f = Regex("Desde el\\s+(\\d{2}/\\d{2}/\\d{2,4})\\s+a las\\s+(\\d{1,2}:\\d{2})", RegexOption.IGNORE_CASE)
                .find(tarjeta)
            val remitente = lineas.indexOfFirst { it.equals("Remitente", true) }
            fun despues(rotulo: String): String? {
                val i = lineas.indexOfFirst { it.equals(rotulo, true) }
                return if (i >= 0) lineas.getOrNull(i + 1) else null
            }
            return Resultado(
                estado = estado,
                fecha = f?.let { "${it.groupValues[1]} ${it.groupValues[2]}" },
                origen = if (remitente >= 2) lineas[remitente - 2] else null,
                destino = if (remitente >= 2) lineas[remitente - 1] else null,
                contenido = despues("Contenido"),
                pago = Regex("Estado de\\s+pago\\s+((?:No\\s+)?\\p{L}+)", RegexOption.IGNORE_CASE).find(tarjeta)?.groupValues?.get(1),
            )
        }
    }
}
