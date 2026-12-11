package pe.shalom.worker

import org.json.JSONObject

/** JavaScript que se inyecta en la web de Shalom dentro del WebView. */
object Scripts {

    /**
     * Se ejecuta antes que los scripts de la página. Captura:
     *  - los objetos que la web descifra con JSON.parse (datos del rastreo ya en claro);
     *  - las respuestas de red de la búsqueda y del login (fetch y XMLHttpRequest).
     */
    val HOOK = """
        (function () {
          if (window.__shalomHook) return;
          window.__shalomHook = true;
          window.__shalomCapturas = [];
          window.__shalomRed = [];
          var KW = /estado|origen|destino|movimiento|historial|seguimiento|tracking|token/i;
          function guardar(o, t) {
            try {
              if (!o || typeof o !== 'object') return;
              if (Object.prototype.hasOwnProperty.call(o, 'encrypted')) return;
              t = t || JSON.stringify(o);
              if (t.length > 800000 || !KW.test(t)) return;
              if (window.__shalomCapturas.length < 40) window.__shalomCapturas.push(o);
            } catch (e) {}
          }
          var P = JSON.parse;
          JSON.parse = function (t, r) {
            var o = P.call(this, t, r);
            if (typeof t === 'string') guardar(o, t);
            return o;
          };
          function red(url, status, body) {
            try {
              url = String(url || '');
              if (!/rastrea\/buscar|pro\/login/.test(url)) return;
              if (window.__shalomRed.length < 20)
                window.__shalomRed.push({url: url, status: status, body: String(body || '').slice(0, 200000), t: Date.now()});
            } catch (e) {}
          }
          var F = window.fetch;
          if (F) {
            window.fetch = function () {
              var a = arguments;
              return F.apply(this, a).then(function (resp) {
                try {
                  var u = (a[0] && a[0].url) || a[0];
                  resp.clone().text().then(function (b) { red(u, resp.status, b); });
                } catch (e) {}
                return resp;
              });
            };
          }
          var O = XMLHttpRequest.prototype.open, S = XMLHttpRequest.prototype.send;
          XMLHttpRequest.prototype.open = function (m, u) { this.__u = u; return O.apply(this, arguments); };
          XMLHttpRequest.prototype.send = function () {
            var x = this;
            x.addEventListener('loadend', function () {
              var b = '';
              try { b = (x.responseType === '' || x.responseType === 'text') ? x.responseText : JSON.stringify(x.response); } catch (e) {}
              red(x.__u, x.status, b);
            });
            return S.apply(this, arguments);
          };
        })();
    """.trimIndent()

    private val UTIL = """
        function vis(e) { return !!e && e.offsetParent !== null && !e.disabled; }
        function campos() {
          return Array.prototype.slice.call(document.querySelectorAll('input')).filter(function (e) {
            return vis(e) && ['hidden', 'checkbox', 'radio', 'submit', 'button', 'file'].indexOf(e.type) < 0;
          });
        }
        function texto(e) {
          var l = (e.labels && e.labels[0]) ? e.labels[0].textContent : '';
          return [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.getAttribute('formcontrolname'), l].join(' ');
        }
        var SETTER = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        function poner(e, v) {
          e.focus();
          SETTER.call(e, v);
          e.dispatchEvent(new Event('input', {bubbles: true}));
          e.dispatchEvent(new Event('change', {bubbles: true}));
          e.blur();
        }
        function pulsar(re, ref) {
          var bs = Array.prototype.slice.call(document.querySelectorAll('button, input[type=submit], a.btn, [role=button]')).filter(vis);
          var b = bs.filter(function (x) { return re.test(x.textContent || x.value || ''); })[0]
               || bs.filter(function (x) { return x.type === 'submit'; })[0];
          if (b) { b.click(); return true; }
          if (ref && ref.form) { if (ref.form.requestSubmit) ref.form.requestSubmit(); else ref.form.submit(); return true; }
          return false;
        }
    """.trimIndent()

    /** Llena N° de orden y código y pulsa Buscar. */
    fun buscar(numero: String, codigo: String): String = """
        (function (num, cod) {
          $UTIL
          window.__shalomCapturas = [];
          window.__shalomRed = [];
          var ins = campos().filter(function (e) { return e.type !== 'password'; });
          var c = ins.filter(function (e) { return /codigo|código|clave/i.test(texto(e)); })[0] || null;
          var n = ins.filter(function (e) { return e !== c && /numero|número|n°|nro|orden|guia|guía/i.test(texto(e)); })[0] || null;
          if ((!n || !c) && ins.length >= 2) { n = ins[0]; c = ins[1]; }
          if (!n || !c) return {estado: 'sin_formulario', campos: ins.length, url: location.href};
          poner(n, num);
          poner(c, cod);
          if (!pulsar(/buscar|rastrear|consultar/i, c)) return {estado: 'sin_boton', url: location.href};
          return {estado: 'enviado', url: location.href};
        })(${JSONObject.quote(numero)}, ${JSONObject.quote(codigo)})
    """.trimIndent()

    /** Inicia sesión en Shalom Pro si la página muestra el formulario de login. */
    fun login(email: String, password: String): String = """
        (function (em, pw) {
          $UTIL
          var p = campos().filter(function (e) { return e.type === 'password'; })[0];
          if (!p) return {estado: 'sin_login', url: location.href};
          var u = campos().filter(function (e) {
            return e.type === 'email' || /email|correo|usuario|user/i.test(texto(e));
          })[0] || campos().filter(function (e) { return e.type !== 'password'; })[0];
          if (!u) return {estado: 'sin_usuario', url: location.href};
          poner(u, em);
          poner(p, pw);
          if (!pulsar(/ingresar|iniciar|entrar|acceder|login/i, p)) return {estado: 'sin_boton', url: location.href};
          return {estado: 'enviado', url: location.href};
        })(${JSONObject.quote(email)}, ${JSONObject.quote(password)})
    """.trimIndent()

    const val PIDE_LOGIN = """
        (function () {
          var p = Array.prototype.slice.call(document.querySelectorAll('input[type=password]'))
            .filter(function (e) { return e.offsetParent !== null; });
          return {login: p.length > 0, url: location.href};
        })()
    """

    const val ESTADO = """
        (function () {
          var r = (window.__shalomRed || []);
          return {
            busquedas: r.filter(function (x) { return /rastrea\/buscar/.test(x.url); }).length,
            logins: r.filter(function (x) { return /pro\/login/.test(x.url); }).length,
            capturas: (window.__shalomCapturas || []).length,
            hook: !!window.__shalomHook,
            url: location.href
          };
        })()
    """

    const val RECOLECTAR = """
        (function () {
          var red = (window.__shalomRed || []).filter(function (x) { return /rastrea\/buscar/.test(x.url); });
          var ult = red[red.length - 1];
          var crudo = null;
          if (ult) { try { crudo = JSON.parse(ult.body); } catch (e) { crudo = null; } }
          return {
            capturas: window.__shalomCapturas || [],
            crudo: crudo,
            status: ult ? ult.status : null,
            texto: (document.body ? document.body.innerText : '').slice(0, 20000),
            url: location.href
          };
        })()
    """
}
