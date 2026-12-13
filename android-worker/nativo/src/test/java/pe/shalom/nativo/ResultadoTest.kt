package pe.shalom.nativo

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ResultadoTest {
    private val tarjeta = "ENTREGADO\n123456789 - ABCD\nDesde el 09/12/26 a las 17:01\n" +
        "Entregado a Persona Prueba el día 09/12/26 a las 17:01\ncon DNI 00000000\nChao\nPicota\n" +
        "Remitente\nUno\nDestinatario\nDos\nContenido\n1 Paquete Xxs\nEstado de\npago\nCancelado"

    @Test
    fun leeElResultado() {
        val r = Resultado.leer(tarjeta, "123456789", "abcd")!!
        assertEquals("ENTREGADO", r.estado)
        assertEquals("entregado", r.etapa)
        assertEquals("09/12/26 17:01", r.fecha)
        assertEquals("Chao", r.origen)
        assertEquals("Picota", r.destino)
        assertEquals("1 Paquete Xxs", r.contenido)
        assertEquals("Cancelado", r.pago)
    }

    @Test
    fun leePagoPendienteEnDestino() {
        val r = Resultado.leer(
            tarjeta.replace("ENTREGADO", "EN DESTINO").replace("Cancelado", "No Cancelado\nPagar"),
            "123456789", "ABCD",
        )!!
        assertEquals("destino", r.etapa)
        assertEquals("No Cancelado", r.pago)
    }

    @Test
    fun ignoraOtraOrden() {
        assertNull(Resultado.leer(tarjeta, "999999999", "ABCD"))
    }
}
