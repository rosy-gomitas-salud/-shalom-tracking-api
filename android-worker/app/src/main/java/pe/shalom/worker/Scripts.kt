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
              if (!/rastrea\/buscar|\/web\/pro\//.test(url)) return;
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

    // ------------------------------------------------------------------ registro de envíos
    private val REG = """
        function norm(s) { return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/\s+/g, ' ').trim(); }
        function vis(e) { return !!e && (e.offsetParent !== null || (e.getClientRects && e.getClientRects().length > 0)); }
        function lista(q) { return Array.prototype.slice.call(document.querySelectorAll(q)); }
        function rotulo(e) {
          var t = [];
          try { if (e.labels) for (var i = 0; i < e.labels.length; i++) t.push(e.labels[i].textContent); } catch (x) {}
          var ids = e.getAttribute('aria-labelledby');
          if (ids) ids.split(' ').forEach(function (id) { var n = document.getElementById(id); if (n) t.push(n.textContent); });
          var p = e.closest('label'); if (p) t.push(p.textContent);
          var g = e.closest('.form-group,.mb-3,.field,.form-field,.p-field,mat-form-field,div');
          if (g && g.querySelectorAll('input,select,textarea').length <= 1) {
            var l = g.querySelector('label,.label,legend'); if (l) t.push(l.textContent);
          }
          var s = e.previousElementSibling;
          if (s && s.textContent && s.textContent.length < 60) t.push(s.textContent);
          return t.join(' ');
        }
        function texto(e) {
          return [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.getAttribute('formcontrolname'),
                  e.getAttribute('data-testid'), rotulo(e)].join(' ');
        }
        function raiz() {
          var t = window.__alcance;
          if (!t) return document;
          var hs = lista('h1,h2,h3,h4,h5,legend,label,p,span,div').filter(function (x) {
            var q = norm(x.textContent).replace(/^[^a-z0-9]+/, '');
            return vis(x) && q.indexOf(t) === 0 && q.length < t.length + 40;
          });
          if (!hs.length) return document;
          hs.sort(function (a, b) { return a.textContent.length - b.textContent.length; });
          var p = hs[0];
          while (p && p !== document.body) {
            if (p.querySelectorAll('input').length >= 4) return p;
            p = p.parentElement;
          }
          return document;
        }
        function controles() {
          return Array.prototype.slice.call(raiz().querySelectorAll('input,select,textarea,[role=combobox]')).filter(function (e) {
            return vis(e) && ['hidden', 'checkbox', 'radio', 'submit', 'button', 'file'].indexOf(e.type) < 0;
          });
        }
        var PAT = {
          origen: /origen|remit/, destino: /destino/, dni: /dni|documento|\bdoc\b/, apellidoP: /apellido pa|paterno/, apellidoM: /apellido ma|materno/,
          nombres: /nombre/, celular: /celular|telefono|movil|whatsapp|\bcel\b/, contenido: /contenido|producto|descripcion|mercader|declara/,
          clave: /clave|\bpin\b|secreto|contrasena/, paquete: /paquete|tamano|medida/, referencia: /referencia|observ|nota|comentario/
        };
        var EXC = { nombres: /apellid|agencia|destino|origen|contenido/, dni: /celular|telefono/, celular: /dni/ };
        function hallar(rol) {
          var l = controles();
          for (var i = 0; i < l.length; i++) {
            var t = norm(texto(l[i]));
            if (PAT[rol].test(t) && !(EXC[rol] && EXC[rol].test(t))) return l[i];
          }
          if (rol === 'contenido') { var s = lista('select').filter(vis)[0]; if (s) return s; }
          return null;
        }
        function leer(e) {
          if (!e) return null;
          if (e.tagName === 'SELECT') return e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : '';
          if ('value' in e && e.tagName !== 'DIV') return String(e.value || '');
          return (e.textContent || '').trim();
        }
        function poner(e, v, blur) {
          var proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
          e.focus();
          Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, v);
          e.dispatchEvent(new Event('input', {bubbles: true}));
          e.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true}));
          e.dispatchEvent(new Event('change', {bubbles: true}));
          if (blur) e.blur();
        }
        function clic(x) {
          try { x.scrollIntoView({block: 'center'}); } catch (e) {}
          var r = x.getBoundingClientRect(), o = {bubbles: true, cancelable: true, view: window, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};
          ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach(function (t) {
            try { x.dispatchEvent(t.indexOf('pointer') === 0 ? new PointerEvent(t, o) : new MouseEvent(t, o)); } catch (e) {}
          });
          x.dispatchEvent(new MouseEvent('click', o));
        }
        function coincide(texto, valor) {
          var a = norm(texto), b = norm(valor);
          if (a === b) return 2;
          if (a.indexOf(b) >= 0) return 1;
          var tk = b.split(' ').filter(Boolean);
          return tk.length && tk.every(function (k) { return a.indexOf(k) >= 0; }) ? 1 : 0;
        }
    """.trimIndent()

    /** Lista los campos y botones visibles de la página actual (no llena nada). */
    val INSPECCIONAR: String = """
        (function () {
          $REG
          var cs = lista('input,select,textarea,[role=combobox],button,[role=button],[role=radio],a.btn').filter(vis).slice(0, 150).map(function (e) {
            var o = {
              tag: e.tagName.toLowerCase(), tipo: e.type || e.getAttribute('role') || '', nombre: e.name || '', id: e.id || '',
              placeholder: e.placeholder || '', aria: e.getAttribute('aria-label') || '', fcn: e.getAttribute('formcontrolname') || '',
              rotulo: rotulo(e).replace(/\s+/g, ' ').trim().slice(0, 80),
              texto: e.tagName === 'INPUT' ? '' : (e.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60),
              valor: e.type === 'password' ? '' : String(e.value || '').slice(0, 60),
              solo_lectura: !!e.readOnly, obligatorio: !!e.required, deshabilitado: !!e.disabled, clase: String(e.className || '').slice(0, 60)
            };
            if (e.tagName === 'SELECT') o.opciones = Array.prototype.slice.call(e.options).slice(0, 40).map(function (x) { return x.text.trim(); });
            return o;
          });
          return {
            url: location.href, titulo: document.title,
            titulos: lista('h1,h2,h3,legend').filter(vis).map(function (x) { return x.textContent.trim(); }).slice(0, 20),
            controles: cs, iframes: document.querySelectorAll('iframe').length,
            enlaces: lista('a[href]').filter(vis).slice(0, 80).map(function (a) { return {texto: (a.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 50), href: a.getAttribute('href')}; }),
            texto: (document.body ? document.body.innerText : '').slice(0, 3000)
          };
        })()
    """.trimIndent()

    /** Llena un campo del formulario según su rol (dni, nombres, destino…). */
    fun regCampo(rol: String, valor: String, blur: Boolean): String = """
        (function (rol, v, blur) {
          $REG
          var e = hallar(rol);
          if (!e) return {estado: 'no_campo'};
          if (e.readOnly || e.disabled) return {estado: 'solo_lectura', leido: leer(e)};
          if (e.tagName === 'SELECT') {
            var ops = Array.prototype.slice.call(e.options), mejor = null, pt = 0;
            ops.forEach(function (o) { var c = coincide(o.text, v); if (c > pt) { pt = c; mejor = o; } });
            if (!mejor) return {estado: 'sin_opcion', tipo: 'select', opciones: ops.slice(0, 20).map(function (o) { return o.text.trim(); })};
            e.value = mejor.value;
            e.dispatchEvent(new Event('input', {bubbles: true}));
            e.dispatchEvent(new Event('change', {bubbles: true}));
            return {estado: 'ok', tipo: 'select', leido: leer(e)};
          }
          poner(e, v, blur);
          return {estado: 'ok', tipo: 'texto', leido: leer(e)};
        })(${JSONObject.quote(rol)}, ${JSONObject.quote(valor)}, $blur)
    """.trimIndent()

    /** Elige, en la lista desplegable abierta, la opción que coincide con el valor. */
    fun regElegir(valor: String): String = """
        (function (v) {
          $REG
          var SEL = '.multiselect__option,.multiselect__element,[role=option],mat-option,.dropdown-item,.autocomplete-item,.ng-option,.select2-results__option,' +
                    '.vs__dropdown-option,.p-autocomplete-item,.p-dropdown-item,.suggestion,ul.dropdown-menu li,ul[role=listbox] li';
          var ops = lista(SEL).filter(vis);
          if (!ops.length) {
            // Shalom Pro: opciones con formato «DEPARTAMENTO / PROVINCIA / DISTRITO / AGENCIA»
            ops = lista('li,div,span,a,button,p').filter(function (x) {
              var t = x.textContent || '';
              return vis(x) && (t.match(/ \/ /g) || []).length >= 2 && t.length < 220 &&
                !Array.prototype.some.call(x.children, function (h) { return ((h.textContent || '').match(/ \/ /g) || []).length >= 2; });
            });
          }
          var quiere = norm(v), aereo = /aereo/.test(quiere), mejor = null, pt = 0;
          ops.forEach(function (o) {
            var t = norm(o.textContent);
            if (!aereo && /aereo/.test(t)) return;
            var ult = t.split(' / ').pop().trim();
            var c = ult === quiere ? 3 : coincide(o.textContent, v);
            if (c > pt) { pt = c; mejor = o; }
          });
          if (!mejor) return {estado: 'sin_opcion', opciones: ops.slice(0, 8).map(function (o) { return o.textContent.trim().slice(0, 80); })};
          clic(mejor);
          return {estado: 'elegida', texto: mejor.textContent.trim().slice(0, 100), exacta: pt >= 2};
        })(${JSONObject.quote(valor)})
    """.trimIndent()

    /** Para tamaños de paquete mostrados como botones/tarjetas en vez de un campo. */
    fun regPaquete(valor: String): String = """
        (function (v) {
          $REG
          var n = norm(v);
          var c = lista('button,label,[role=radio],[role=button],li,span,div').filter(function (x) {
            return vis(x) && norm(x.textContent) === n && !Array.prototype.some.call(x.children, function (h) { return norm(h.textContent) === n; });
          });
          if (!c.length) return {estado: 'no_campo'};
          clic(c[0]);
          return {estado: 'ok', leido: v};
        })(${JSONObject.quote(valor)})
    """.trimIndent()

    /** Pulsa el elemento visible más pequeño cuyo texto empieza por el pedido (botones/tarjetas sin enlace). */
    fun clicTexto(texto: String): String = """
        (function (v) {
          $REG
          var n = norm(v);
          var c = lista('a,button,[role=button],[role=link],[role=radio],label,li,h1,h2,h3,h4,p,span,div').filter(function (x) {
            var t = norm(x.textContent);
            return vis(x) && t.indexOf(n) === 0 && t.length < n.length + 80;
          });
          if (!c.length) return {estado: 'no_encontrado'};
          var btn = c.filter(function (x) { return /^(a|button)${'$'}/i.test(x.tagName) || /button|link|radio/.test(x.getAttribute('role') || ''); });
          var el;
          if (btn.length) { btn.sort(function (a, b) { return a.textContent.length - b.textContent.length; }); el = btn[0]; }
          else { c.sort(function (a, b) { return b.textContent.length - a.textContent.length; }); el = c[0]; }
          clic(el);
          var pad = [], p = el;
          for (var i = 0; i < 3 && p; i++) { pad.push(p.tagName.toLowerCase() + '.' + String(p.className || '').slice(0, 60)); p = p.parentElement; }
          var deshab = lista('button').filter(vis).map(function (b) { return b.textContent.trim().slice(0, 20) + (b.disabled ? ' [deshabilitado]' : ''); });
          return {estado: 'pulsado', texto: el.textContent.trim().slice(0, 60), elemento: pad, botones: deshab};
        })(${JSONObject.quote(texto)})
    """.trimIndent()

    /** Lee lo que quedó escrito en cada campo y si el origen aparece en la página. */
    fun regLeer(origen: String): String = """
        (function (origen) {
          $REG
          var out = {};
          Object.keys(PAT).forEach(function (r) { var e = hallar(r); out[r] = e ? {valor: leer(e), solo_lectura: !!(e.readOnly || e.disabled)} : null; });
          return {campos: out, origen_en_pagina: norm(document.body ? document.body.innerText : '').indexOf(norm(origen)) >= 0, url: location.href};
        })(${JSONObject.quote(origen)})
    """.trimIndent()

    /** Pulsa el botón final de registro. Solo se llama en modo real. Sin adivinar: si hay duda, no pulsa. */
    const val REG_ENVIAR = """
        (function () {
          function norm(s) { return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/\s+/g, ' ').trim(); }
          function vis(e) { return !!e && e.offsetParent !== null && !e.disabled; }
          var bs = Array.prototype.slice.call(document.querySelectorAll('button,input[type=submit],[role=button],a.btn')).filter(vis).filter(function (b) {
            var t = norm(b.textContent || b.value);
            return /registrar|enviar|guardar|crear|generar|finalizar|emitir/.test(t) && !/cancelar|volver|limpiar|buscar|atras|regresar|cerrar/.test(t);
          });
          var pref = bs.filter(function (b) { return /registrar/.test(norm(b.textContent || b.value)); });
          var b = pref.length === 1 ? pref[0] : (bs.length === 1 ? bs[0] : null);
          if (!b) return {estado: bs.length ? 'ambiguo' : 'sin_boton', botones: bs.map(function (x) { return (x.textContent || x.value || '').trim().slice(0, 40); })};
          var txt = (b.textContent || b.value || '').trim().slice(0, 40);
          b.click();
          return {estado: 'enviado', boton: txt};
        })()
    """

    /** Si aparece un diálogo de confirmación tras registrar, lo acepta. Solo en modo real. */
    const val REG_CONFIRMAR_DIALOGO = """
        (function () {
          function norm(s) { return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/\s+/g, ' ').trim(); }
          var ds = Array.prototype.slice.call(document.querySelectorAll('[role=dialog],[role=alertdialog],.modal.show,.swal2-popup,.p-dialog'))
            .filter(function (d) { return d.offsetParent !== null || d.getClientRects().length > 0; });
          for (var i = 0; i < ds.length; i++) {
            var bs = Array.prototype.slice.call(ds[i].querySelectorAll('button')).filter(function (b) { return !b.disabled; });
            var ok = bs.filter(function (b) { return /^(si|si, .*|aceptar|confirmar|continuar|registrar)$/.test(norm(b.textContent)); })[0];
            if (ok) { var t = ok.textContent.trim(); ok.click(); return {estado: 'aceptado', boton: t}; }
          }
          return {estado: 'sin_dialogo'};
        })()
    """

    /** Busca el N° de registro/orden en la página y en las respuestas capturadas. */
    fun regResultado(dni: String, celular: String): String = """
        (function (dni, cel) {
          var t = document.body ? document.body.innerText : '';
          function valido(n) { return n && n !== dni && n !== cel && /^[0-9]{5,12}${'$'}/.test(n); }
          var n = null, m, m2 = t.match(/\b[A-Z][0-9]{2,4}\s*-\s*[0-9]{6,12}\b/);
          if (m2) n = m2[0].replace(/\s+/g, ' ');
          var re = /(?:n[°º.]?|numero|nro\.?|orden|guia|registro|codigo)[^0-9]{0,25}([0-9]{5,12})/ig;
          while (!n && (m = re.exec(t)) !== null) { if (valido(m[1])) { n = m[1]; break; } }
          function buscar(o, d) {
            if (!o || d > 6) return null;
            if (typeof o !== 'object') return null;
            for (var k in o) {
              var v = o[k];
              if (/^(numero_?orden|nro_?orden|numero|orden|guia|codigo_?orden|numero_?registro)${'$'}/i.test(k) && (typeof v === 'string' || typeof v === 'number') && valido(String(v))) return String(v);
              var r = buscar(v, d + 1); if (r) return r;
            }
            return null;
          }
          var capt = window.__shalomCapturas || [];
          for (var i = capt.length - 1; i >= 0 && !n; i--) n = buscar(capt[i], 0);
          var red = (window.__shalomRed || []).filter(function (x) { return /\/web\/pro\//.test(x.url) && !/login/.test(x.url); })
            .map(function (x) { return {url: x.url, status: x.status, body: String(x.body).slice(0, 1200)}; });
          var errs = Array.prototype.slice.call(document.querySelectorAll('[role=alert],.alert-danger,.invalid-feedback,.text-danger,.swal2-popup,.toast-error,.Toastify__toast--error'))
            .filter(function (x) { return x.offsetParent !== null || x.getClientRects().length > 0; })
            .map(function (x) { return x.textContent.trim().replace(/\s+/g, ' ').slice(0, 160); }).filter(Boolean).slice(0, 5);
          return {n_registro: n, exito_texto: /registrad[oa]|exito|correctamente|generad[oa]/i.test(t), errores: errs, red: red, url: location.href, texto: t.slice(0, 1500)};
        })(${JSONObject.quote(dni)}, ${JSONObject.quote(celular)})
    """.trimIndent()

    // ------------------------------------------------------------------ asistente por pasos (Shalom Pro)
    const val WIZ_PASO = """
        (function () {
          var t = (document.body ? document.body.innerText : '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/\s+/g, ' ');
          var p = 'desconocido';
          if (/n\S{0,2} de registro|envio registrado|pendiente de confirmacion/.test(t)) p = 'resultado';
          else if (t.indexOf('declaracion jurada') >= 0) p = 'declaracion';
          else if (t.indexOf('quien recibira') >= 0) p = 'destinatario';
          else if (t.indexOf('a donde deseas enviar') >= 0) p = 'ruta';
          else if (t.indexOf('que tipo de producto') >= 0) p = 'tipo';
          else if (t.indexOf('recojo pro') >= 0) p = 'home';
          return {paso: p, url: location.href};
        })()
    """

    const val WIZ_TARIFA = """
        (function () {
          var t = document.body ? document.body.innerText : '';
          var m = t.match(/S\/\s*([0-9]+(?:\.[0-9]{1,2})?)/g);
          return {tarifa: m ? m[m.length - 1].replace(/\s+/g, '') : null};
        })()
    """

    fun setAlcance(titulo: String): String =
        "(function () { window.__alcance = ${JSONObject.quote(titulo)}; return {ok: true}; })()"

    /** Abre un selector con buscador (Origen / Destino). */
    fun wizCombo(rotulo: String, nivel: Int): String = """
        (function (r, nivel) {
          $REG
          var n = norm(r);
          var c = lista('input,[role=combobox],button,div,span').filter(function (x) {
            return vis(x) && (norm(x.placeholder || '') === n || norm(x.getAttribute('aria-label') || '') === n ||
                   (x.children.length === 0 && norm(x.textContent) === n));
          });
          if (!c.length) return {estado: 'no_campo'};
          var el = c[0];
          for (var i = 0; i < nivel && el.parentElement; i++) el = el.parentElement;
          ['touchstart', 'touchend'].forEach(function (t) { try { el.dispatchEvent(new Event(t, {bubbles: true, cancelable: true})); } catch (e) {} });
          clic(el); try { el.focus(); } catch (e) {}
          return {estado: 'ok', tag: el.tagName.toLowerCase(), clase: String(el.className || '').slice(0, 40)};
        })(${JSONObject.quote(rotulo)}, $nivel)
    """.trimIndent()

    /** ¿Se abrió el buscador del selector? */
    fun wizBuscador(rotulo: String): String = """
        (function (r) {
          $REG
          var n = norm(r), a = document.activeElement;
          var hay = lista('input').filter(function (x) { return vis(x) && norm(x.placeholder || '') === n; }).length > 0 ||
                    (a && a.tagName === 'INPUT' && vis(a));
          return {presente: !!hay, opciones: lista('li,div,span').filter(function (x) { return vis(x) && ((x.textContent || '').match(/ \/ /g) || []).length >= 2; }).length};
        })(${JSONObject.quote(rotulo)})
    """.trimIndent()

    /** Escribe en el buscador que se abrió dentro del selector. */
    fun wizEscribir(rotulo: String, valor: String): String = """
        (function (r, v) {
          $REG
          var n = norm(r), a = document.activeElement;
          var el = (a && a.tagName === 'INPUT') ? a : null;
          if (!el) {
            var c = lista('input').filter(function (x) { return vis(x) && norm(x.placeholder || '') === n; });
            el = c.length ? c[c.length - 1] : null;
          }
          if (!el) return {estado: 'sin_buscador'};
          poner(el, v, false);
          // Teclado real simulado: algunos buscadores filtran solo con eventos de tecla/entrada.
          try {
            el.focus();
            var setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            setter.call(el, '');
            for (var i = 0; i < v.length; i++) {
              var ch = v.charAt(i);
              el.dispatchEvent(new KeyboardEvent('keydown', {key: ch, bubbles: true}));
              setter.call(el, v.slice(0, i + 1));
              el.dispatchEvent(new InputEvent('input', {data: ch, inputType: 'insertText', bubbles: true}));
              el.dispatchEvent(new KeyboardEvent('keyup', {key: ch, bubbles: true}));
            }
            el.dispatchEvent(new Event('change', {bubbles: true}));
          } catch (e) {}
          return {estado: 'ok', valor: el.value};
        })(${JSONObject.quote(rotulo)}, ${JSONObject.quote(valor)})
    """.trimIndent()

    /** Foto del estado del buscador para diagnóstico. */
    fun wizSondeo(valor: String): String = """
        (function (v) {
          $REG
          var a = document.activeElement, q = norm(v);
          return {
            activo: a ? (a.tagName + '|' + (a.placeholder || '') + '|' + (a.value || '')) : null,
            inputs: lista('input').filter(vis).map(function (x) { return (x.type || '') + '|' + (x.placeholder || '') + '|' + (x.value || '') + '|ro=' + (x.readOnly ? 1 : 0); }).slice(0, 8),
            roles: lista('[role=listbox],[role=option],[role=dialog],dialog,.modal,ul').filter(vis).map(function (x) { return x.tagName.toLowerCase() + '.' + String(x.className || '').slice(0, 25) + ':' + (x.textContent || '').trim().slice(0, 50); }).slice(0, 8),
            con_valor: lista('li,div,span,a,button,p').filter(function (x) { return vis(x) && x.children.length === 0 && norm(x.textContent).indexOf(q) >= 0; }).map(function (x) { return x.tagName.toLowerCase() + ':' + (x.textContent || '').trim().slice(0, 70); }).slice(0, 8)
          };
        })(${JSONObject.quote(valor)})
    """.trimIndent()

    /** Pulsa una tecla del teclado numérico en pantalla (clave de seguridad). */
    fun wizTeclado(digito: String): String = """
        (function (d) {
          $REG
          var c = lista('button,[role=button],div,span,td,li,a').filter(function (x) {
            return vis(x) && (x.textContent || '').trim() === d;
          });
          if (!c.length) return {estado: 'no_encontrada'};
          var b = c.filter(function (x) { return x.tagName === 'BUTTON' || x.getAttribute('role') === 'button'; });
          clic(b.length ? b[0] : c[0]);
          return {estado: 'ok'};
        })(${JSONObject.quote(digito)})
    """.trimIndent()

    /** Cierra anuncios/ventanas emergentes (botón «Cerrar» / ×) que tapan la página. */
    const val CERRAR_ANUNCIOS = """
        (function () {
          function vis(e) { return !!e && (e.offsetParent !== null || e.getClientRects().length > 0); }
          var q = Array.prototype.slice.call(document.querySelectorAll(
            '[aria-label="Cerrar"],[aria-label="cerrar"],[aria-label="Close"],[aria-label="close"],button.close,.modal-close,.btn-close')).filter(vis);
          q.forEach(function (b) { try { b.click(); } catch (e) {} });
          return {cerrados: q.length};
        })()
    """

    const val REG_LIMPIAR = """
        (function () { window.__shalomCapturas = []; window.__shalomRed = []; return {ok: true}; })()
    """
}
