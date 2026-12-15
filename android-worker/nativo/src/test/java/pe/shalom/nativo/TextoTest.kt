package pe.shalom.nativo

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TextoTest {
    @Test fun espaciosDeShalom() {
        assertEquals("a donde deseas enviar", Texto.norm("A dónde deseas\u00a0 enviar"))
    }

    @Test fun apellidos() {
        assertEquals("PEREZ" to "SOTO", Texto.apellidos("PEREZ SOTO"))
        assertEquals("DE LA CRUZ" to "SOTO", Texto.apellidos("DE LA CRUZ SOTO"))
        assertEquals("PEREZ" to "", Texto.apellidos("PEREZ"))
    }

    @Test fun numeroDeRegistro() {
        assertEquals("123456789-AB12", Texto.nRegistro("registro: 123456789-\nAB12 para"))
        assertNull(Texto.nRegistro("DNI : 12345678"))
    }

    @Test fun contenido() {
        assertTrue(Texto.esContenido("Cosméticos / Bisutería (Uso personal)", "bisuteria"))
        assertTrue(Texto.esContenido("Ropa (Uso personal)", "Ropa"))
        assertFalse(Texto.esContenido("Ropa (Uso personal)", "Calzado"))
    }

    @Test fun paquete() {
        assertEquals("caja paquete xxs", Texto.tarjeta("XXS"))
        assertEquals("sobre", Texto.tarjeta("Sobre"))
    }

    @Test fun tarjetaExacta() {
        assertTrue(Texto.esTarjeta("Caja Paquete XXS\n15 x 20", "caja paquete xxs"))
        assertFalse(Texto.esTarjeta("Caja Paquete XS", "caja paquete xxs"))
        assertFalse(Texto.esTarjeta("Caja Paquete XXS", "caja paquete s"))
    }
}
