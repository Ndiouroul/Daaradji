/* DARRAJII-XAMXAM — scripts d'interface (sans dépendance, compatibles avec la CSP stricte : aucun script en ligne).
   Sécurité : aucun innerHTML ni eval ; le DOM est construit avec createElement / textContent ; les données
   reçues du serveur sont validées avant usage. */
(function () {
  "use strict";
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };
  function show(el, yes) { if (el) el.classList.toggle("hidden", !yes); }
  function opt(value, label) { var o = document.createElement("option"); o.value = value; o.textContent = label == null ? value : label; return o; }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }

  /* ---------------------------------------------------------------- menu unique (mobile) */
  (function () {
    var toggle = $("#nav-toggle"), menu = $("#mobile-menu"), bar = $(".topbar");
    if (!toggle || !menu || !bar) return;
    function setMenu(open) {
      bar.classList.toggle("open", open);
      document.body.classList.toggle("menu-open", open);
      menu.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.setAttribute("aria-label", open ? "Fermer le menu" : "Ouvrir le menu");
    }
    toggle.addEventListener("click", function () { setMenu(!bar.classList.contains("open")); });
    menu.addEventListener("click", function (e) { if (e.target.closest("a")) setMenu(false); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") setMenu(false); });
    window.addEventListener("resize", function () { if (window.innerWidth > 820) setMenu(false); });
  })();

  /* ---------------------------------------------------------------- messages flash */
  $$(".alert[data-autoclose]").forEach(function (el) { setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 7000); });
  document.addEventListener("click", function (e) {
    var close = e.target.closest(".alert .close");
    if (close) { var a = close.closest(".alert"); a.parentNode.removeChild(a); }
    var pr = e.target.closest("[data-print]");
    if (pr) { e.preventDefault(); window.print(); }
    var cc = e.target.closest("[data-confirm-click]");
    if (cc && !window.confirm(cc.getAttribute("data-confirm-click"))) e.preventDefault();
  });

  /* ---------------------------------------------------------------- confirmation + anti double-clic */
  document.addEventListener("submit", function (e) {
    var form = e.target, msg = form.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
    var btn = e.submitter;
    if (btn && form.method.toLowerCase() === "post") setTimeout(function () { btn.disabled = true; }, 0);
  });

  /* ---------------------------------------------------------------- clés d'idempotence */
  function key() {
    if (window.crypto && crypto.getRandomValues) {
      var b = new Uint8Array(16); crypto.getRandomValues(b);
      return Array.prototype.map.call(b, function (x) { return ("0" + x.toString(16)).slice(-2); }).join("");
    }
    return String(Date.now()) + Math.random().toString(16).slice(2);
  }
  $$("input[data-idempotency]").forEach(function (i) { if (!i.value) i.value = key(); });

  /* ---------------------------------------------------------------- localités : région → communes / zones */
  var cache = {};
  function loadRegion(region) {
    if (!region) return Promise.resolve(null);
    if (cache[region]) return Promise.resolve(cache[region]);
    return fetch("/donnees/localites?region=" + encodeURIComponent(region), { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && Array.isArray(d.communes)) cache[region] = d; return cache[region] || null; })
      .catch(function () { return null; });
  }
  $$("[data-locality]").forEach(function (box) {
    var reg = $("[data-region]", box), com = $("[data-commune]", box);
    if (!reg || !com) return;
    reg.addEventListener("change", function () {
      loadRegion(reg.value).then(function (d) {
        var keep = com.value; clear(com); com.appendChild(opt("", "—"));
        (d ? d.communes : []).forEach(function (c) { if (typeof c === "string") com.appendChild(opt(c)); });
        if (keep) com.value = keep;
        fillZones(d);
      });
    });
  });
  function fillZones(d) {
    var zones = $("[data-zones]");
    if (!zones) return;
    var checked = $$("input[name=zones]:checked", zones).map(function (i) { return i.value; });
    clear(zones);
    if (!d) { var s = document.createElement("span"); s.className = "muted small"; s.textContent = "Choisissez d'abord votre région."; zones.appendChild(s); return; }
    d.departements.forEach(function (dep) {
      if (typeof dep !== "string") return;
      var l = document.createElement("label"), i = document.createElement("input"), sp = document.createElement("span");
      i.type = "checkbox"; i.name = "zones"; i.value = dep; i.checked = checked.indexOf(dep) >= 0;
      sp.textContent = dep; l.appendChild(i); l.appendChild(sp); zones.appendChild(l);
    });
  }
  var zreg = $("[data-signup] [data-region]");
  if (zreg && zreg.value) loadRegion(zreg.value).then(fillZones);

  /* même localité que le parent */
  $$("[data-same-locality]").forEach(function (cb) {
    var box = $("[data-own-locality]", cb.closest("form"));
    var sync = function () { show(box, !cb.checked); $$("select", box || document.createElement("div")).forEach(function (s) { s.required = !cb.checked; }); };
    cb.addEventListener("change", sync); sync();
  });

  /* ---------------------------------------------------------------- classe → série, besoins, matières, examen */
  function classForms() { return $$("form").filter(function (f) { return $("input[name=class_code][data-cycle]", f); }); }
  classForms().forEach(function (form) {
    var sync = function () {
      var r = $("input[name=class_code]:checked", form);
      var cycle = r ? r.dataset.cycle : "", needs = r && r.dataset.needs === "1", exam = r ? r.dataset.exam : "";
      show($("[data-series]", form), cycle === "high");
      show($("[data-needs-wrap]", form), !!r && needs);
      $$("[data-subject-cycles]", form).forEach(function (l) {
        var ok = !cycle || l.dataset.subjectCycles.split(" ").indexOf(cycle) >= 0;
        if (l.closest("[data-needs-block]")) { show(l, ok); if (!ok) { var i = $("input", l); if (i) i.checked = false; } }
      });
      $$("[data-exam-only]", form).forEach(function (l) {
        show(l, !!exam); var i = $("input", l); if (!exam && i && i.checked) { i.checked = false; var f = $("input[name$=goal][value=notes]", form); if (f) f.checked = true; }
      });
    };
    form.addEventListener("change", function (e) { if (e.target.name === "class_code") sync(); });
    sync();
  });

  /* ---------------------------------------------------------------- inscription : rôle, mineur, matières par cycle */
  var signup = $("[data-signup]");
  if (signup) {
    var syncRole = function () {
      var r = $("input[name=role]:checked", signup), role = r ? r.value : "";
      $$("[data-role-section]", signup).forEach(function (sec) {
        var on = sec.dataset.roleSection.split(" ").indexOf(role) >= 0;
        show(sec, on);
        $$("input,select,textarea", sec).forEach(function (i) { i.disabled = !on; });
      });
    };
    var by = $("[data-birth-year]", signup), minor = $("[data-minor]", signup);
    var syncMinor = function () {
      var y = parseInt(by && by.value, 10), now = new Date().getFullYear();
      show(minor, y > 1900 && now - y < 18);
    };
    var syncCycles = function () {
      var cycles = $$("input[name=cycles]:checked", signup).map(function (i) { return i.value; });
      $$("[data-role-section=tutor] [data-subject-cycles]", signup).forEach(function (l) {
        var list = l.dataset.subjectCycles.split(" ");
        show(l, !cycles.length || cycles.some(function (c) { return list.indexOf(c) >= 0; }));
      });
    };
    signup.addEventListener("change", function (e) {
      if (e.target.name === "role") syncRole();
      if (e.target.name === "cycles") syncCycles();
    });
    if (by) by.addEventListener("input", syncMinor);
    syncRole(); syncMinor(); syncCycles();
  }

  /* ---------------------------------------------------------------- réservation : adresse si cours à domicile */
  $$("form").forEach(function (form) {
    var block = $("[data-for-delivery]", form);
    if (!block) return;
    var sync = function () {
      var f = $("input[name=formula_code]:checked", form), mode = $("input[name=mode]:checked", form);
      var inperson = (f && f.dataset.delivery === "inperson") || (mode && mode.value === "inperson");
      show(block, !!inperson);
      $$("input", block).forEach(function (i) { i.required = !!inperson; });
    };
    form.addEventListener("change", sync); sync();
  });

  /* ---------------------------------------------------------------- paiement : téléphone, montant */
  $$("form").forEach(function (form) {
    var phone = $("[data-phone]", form);
    if (!phone) return;
    var sync = function () {
      var r = $("input[name=method]:checked", form) || $("select[data-method]", form);
      var mobile = r && (r.tagName === "SELECT" ? r.selectedOptions[0].dataset.mobile : r.dataset.mobile) === "1";
      show(phone, mobile); var i = $("input", phone); if (i) i.required = mobile;
    };
    form.addEventListener("change", sync); sync();
  });
  var weeks = $("[data-weeks]");
  if (weeks) {
    var amount = $("[data-amount]");
    var fmt = function (n) { return n.toLocaleString("fr-FR").replace(/ | /g, " ") + " FCFA"; };
    var calc = function () {
      var d = weeks.dataset, n = Math.min(parseInt(weeks.value, 10) * parseInt(d.perWeek, 10), parseInt(d.due, 10));
      if (amount && n > 0) amount.textContent = fmt(n * parseInt(d.unit, 10));
    };
    weeks.addEventListener("change", calc); calc();
  }

  /* ---------------------------------------------------------------- visibilité des ressources */
  $$("[data-visibility]").forEach(function (sel) {
    var form = sel.closest("form");
    var sync = function () { $$("[data-for-visibility]", form).forEach(function (b) { show(b, b.dataset.forVisibility === sel.value); }); };
    sel.addEventListener("change", sync); sync();
  });

  /* ---------------------------------------------------------------- éditeur de questions */
  var qtype = $("[data-qtype]");
  if (qtype) {
    var form = qtype.closest("form");
    var syncQ = function () { $$("[data-q]", form).forEach(function (b) { show(b, b.dataset.q.split(" ").indexOf(qtype.value) >= 0); }); };
    qtype.addEventListener("change", syncQ); syncQ();
  }

  /* ---------------------------------------------------------------- évaluation chronométrée */
  var dl = $("[data-deadline]");
  if (dl) {
    var end = Date.parse(dl.dataset.deadline);
    if (!isNaN(end)) {
      var tick = function () {
        var s = Math.max(0, Math.round((end - Date.now()) / 1000));
        dl.textContent = "⏱ " + Math.floor(s / 60) + " min " + ("0" + (s % 60)).slice(-2) + " s";
        if (s <= 0) {
          var f = $("form[data-attempt]");
          if (f && !f.dataset.sent) {
            f.dataset.sent = "1";
            var h = document.createElement("input"); h.type = "hidden"; h.name = "action"; h.value = "submit"; f.appendChild(h);
            f.submit();
          }
          return;
        }
        setTimeout(tick, 1000);
      };
      tick();
    }
  }

  /* ---------------------------------------------------------------- discussion : défilement en bas */
  var chat = $(".chat#chat");
  if (chat && !$("#room")) chat.scrollTop = chat.scrollHeight;

  /* ---------------------------------------------------------------- service worker (hors ligne) */
  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("/sw.js").catch(function () {});
  }
})();
