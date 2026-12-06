/* Classe virtuelle DARRAJII-XAMXAM : tableau partagé, discussion, audio / vidéo / écran en WebRTC (maillage pair à pair).
   Aucun innerHTML ni eval ; tous les appels JSON portent le jeton CSRF ; aucun enregistrement. */
(function () {
  "use strict";
  var room = document.getElementById("room");
  if (!room) return;
  var D = room.dataset, LIVE = D.live === "1", HOST = D.host === "1";
  var CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  var canvas = document.getElementById("board"), ctx = canvas.getContext("2d");
  var W = canvas.width, H = canvas.height;
  var st = { op: 0, msg: 0, sig: 0, me: null, canDraw: false, canChat: false, canMedia: false,
             page: 1, pages: [{ number: 1, title: "Tableau", background: "" }], ops: {}, bg: {}, people: [] };
  var tool = "pen", drawing = null, pending = [], mine = [];

  function el(tag, attrs, text) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === "cls") n.className = attrs[k]; else n.setAttribute(k, attrs[k]); });
    if (text != null) n.textContent = text;
    return n;
  }
  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRFToken": CSRF },
      body: JSON.stringify(body) }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) { notice((j && j.message) || "Action impossible."); throw new Error(j.message); }
          return j;
        });
      });
  }
  function notice(text) { addMsg({ kind: "system", content: text, author: "" }); }
  function uid() { return Math.random().toString(36).slice(2, 12); }

  /* ------------------------------------------------------------- tableau */
  function pageOps(p) { return st.ops[p] || (st.ops[p] = []); }
  function pos(ev) {
    var r = canvas.getBoundingClientRect();
    return [Math.round((ev.clientX - r.left) * W / r.width * 10) / 10, Math.round((ev.clientY - r.top) * H / r.height * 10) / 10];
  }
  function render() {
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H);
    var info = st.pages.filter(function (p) { return p.number === st.page; })[0];
    if (info && info.background) {
      var img = st.bg[info.background];
      if (!img) { img = new Image(); img.onload = render; img.src = info.background; st.bg[info.background] = img; }
      if (img.complete && img.naturalWidth) {
        var k = Math.min(W / img.naturalWidth, H / img.naturalHeight);
        ctx.drawImage(img, (W - img.naturalWidth * k) / 2, (H - img.naturalHeight * k) / 2, img.naturalWidth * k, img.naturalHeight * k);
      }
    }
    var list = pageOps(st.page), erased = {}, start = 0;
    list.forEach(function (o, i) { if (o.tool === "clear") start = i + 1; if (o.tool === "erase") erased[o.target] = true; });
    list.slice(start).forEach(function (o) { if (o.tool !== "erase" && !erased[o.id]) paint(o); });
    if (drawing) paint(drawing);
    document.getElementById("pageinfo").textContent = st.page + " / " + st.pages.length;
  }
  function paint(o) {
    ctx.save();
    ctx.strokeStyle = ctx.fillStyle = o.color; ctx.lineWidth = o.width; ctx.lineCap = ctx.lineJoin = "round";
    if (o.tool === "highlighter") { ctx.globalAlpha = 0.3; ctx.lineWidth = o.width * 4; }
    if (o.tool === "pen" || o.tool === "highlighter") {
      ctx.beginPath();
      (o.points || []).forEach(function (p, i) { if (i) ctx.lineTo(p[0], p[1]); else ctx.moveTo(p[0], p[1]); });
      if ((o.points || []).length === 1) ctx.lineTo(o.points[0][0] + 0.1, o.points[0][1]);
      ctx.stroke();
    } else if (o.tool === "line" || o.tool === "arrow") {
      ctx.beginPath(); ctx.moveTo(o.x1, o.y1); ctx.lineTo(o.x2, o.y2); ctx.stroke();
      if (o.tool === "arrow") {
        var a = Math.atan2(o.y2 - o.y1, o.x2 - o.x1), s = 10 + o.width * 2;
        ctx.beginPath(); ctx.moveTo(o.x2, o.y2);
        ctx.lineTo(o.x2 - s * Math.cos(a - 0.4), o.y2 - s * Math.sin(a - 0.4));
        ctx.lineTo(o.x2 - s * Math.cos(a + 0.4), o.y2 - s * Math.sin(a + 0.4)); ctx.closePath(); ctx.fill();
      }
    } else if (o.tool === "rect") {
      ctx.strokeRect(Math.min(o.x1, o.x2), Math.min(o.y1, o.y2), Math.abs(o.x2 - o.x1), Math.abs(o.y2 - o.y1));
    } else if (o.tool === "ellipse") {
      ctx.beginPath();
      ctx.ellipse((o.x1 + o.x2) / 2, (o.y1 + o.y2) / 2, Math.abs(o.x2 - o.x1) / 2, Math.abs(o.y2 - o.y1) / 2, 0, 0, 2 * Math.PI);
      ctx.stroke();
    } else if (o.tool === "text" || o.tool === "formula") {
      ctx.font = (o.tool === "formula" ? "italic " : "") + o.size + "px " + (o.tool === "formula" ? "serif" : "sans-serif");
      ctx.textBaseline = "top";
      String(o.text || "").split("\n").forEach(function (line, i) { ctx.fillText(line, o.x, o.y + i * o.size * 1.25); });
    }
    ctx.restore();
  }
  function base() {
    return { id: uid(), tool: tool, color: document.getElementById("color").value, width: +document.getElementById("width").value };
  }
  function push(o) {
    pageOps(st.page).push(o);
    if (o.tool !== "erase" && o.tool !== "clear") mine.push({ page: st.page, id: o.id });
    pending.push(o); render(); flush();
  }
  var flushing = false;
  function flush() {
    if (flushing || !pending.length) return;
    flushing = true;
    var batch = pending.splice(0, 50), page = st.page;
    post(D.draw, { page: page, ops: batch }).catch(function () {}).then(function () { flushing = false; if (pending.length) flush(); });
  }
  function hit(p) {
    var list = pageOps(st.page);
    for (var i = list.length - 1; i >= 0; i--) {
      var o = list[i], pts = o.points || [[o.x1, o.y1], [o.x2, o.y2], [o.x, o.y]];
      for (var j = 0; j < pts.length; j++) {
        if (pts[j][0] != null && Math.abs(pts[j][0] - p[0]) < 20 && Math.abs(pts[j][1] - p[1]) < 20) return o;
      }
    }
    return null;
  }
  canvas.addEventListener("pointerdown", function (ev) {
    if (!LIVE || !st.canDraw) return;
    var p = pos(ev);
    if (tool === "erase") { var t = hit(p); if (t && t.id) push({ id: uid(), tool: "erase", color: "#000000", width: 1, target: t.id }); return; }
    if (tool === "text" || tool === "formula") {
      var txt = window.prompt(tool === "formula" ? "Formule (ex. x² + 2x − 3 = 0)" : "Texte");
      if (txt) { var o = base(); o.x = p[0]; o.y = p[1]; o.text = txt.slice(0, 500); o.size = 14 + o.width * 4; push(o); }
      return;
    }
    canvas.setPointerCapture(ev.pointerId);
    drawing = base();
    if (tool === "pen" || tool === "highlighter") drawing.points = [p];
    else { drawing.x1 = drawing.x2 = p[0]; drawing.y1 = drawing.y2 = p[1]; }
  });
  canvas.addEventListener("pointermove", function (ev) {
    if (!drawing) return;
    var p = pos(ev);
    if (drawing.points) { if (drawing.points.length < 2000) drawing.points.push(p); } else { drawing.x2 = p[0]; drawing.y2 = p[1]; }
    render();
  });
  function end() { if (drawing) { var o = drawing; drawing = null; push(o); } }
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);

  document.querySelectorAll("#tools [data-tool]").forEach(function (b) {
    b.addEventListener("click", function () {
      tool = b.dataset.tool;
      document.querySelectorAll("#tools [data-tool]").forEach(function (x) { x.classList.toggle("on", x === b); });
    });
  });
  document.getElementById("undo").addEventListener("click", function () {
    for (var i = mine.length - 1; i >= 0; i--) {
      if (mine[i].page === st.page) { var m = mine.splice(i, 1)[0]; push({ id: uid(), tool: "erase", color: "#000000", width: 1, target: m.id }); return; }
    }
  });
  function on(id, fn) { var n = document.getElementById(id); if (n) n.addEventListener("click", fn); }
  on("clear", function () { if (window.confirm("Effacer la page pour tous ?")) push({ id: uid(), tool: "clear", color: "#000000", width: 1 }); });
  on("addpage", function () { post(D.page, { title: "" }).then(function (j) { if (j.first) { st.page = j.first; poll(); } }); });
  on("prev", function () { if (st.page > 1) { st.page--; render(); } });
  on("next", function () { if (st.page < st.pages.length) { st.page++; render(); } });
  var docform = document.getElementById("docform");
  if (docform) docform.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var rid = document.getElementById("docsel").value;
    if (rid) post(D.page, { resource_id: rid }).then(function (j) { if (j.first) { st.page = j.first; poll(); } });
  });
  var quizform = document.getElementById("quizform");
  if (quizform) quizform.addEventListener("submit", function (ev) {
    ev.preventDefault();
    post(D.quiz, { assessment_id: document.getElementById("quizsel").value }).then(function (j) { notice("Quiz attribué à " + j.assigned + " apprenant(s)."); });
  });

  /* ------------------------------------------------------------- discussion et participants */
  var chatBox = document.getElementById("chat");
  function addMsg(m) {
    var d = el("div", { cls: "msg " + (m.kind === "system" ? "sys" : (m.author_id === st.me ? "me" : "them")) });
    if (m.author && m.kind !== "system") d.appendChild(el("strong", {}, m.author + " "));
    d.appendChild(document.createTextNode(m.kind === "quiz" ? "📝 " + m.content + " — à faire dans « Évaluations »" : m.kind === "document" ? "📄 " + m.content : m.content));
    chatBox.appendChild(d);
    chatBox.scrollTop = chatBox.scrollHeight;
  }
  var chatform = document.getElementById("chatform");
  if (chatform) chatform.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var i = document.getElementById("chatinput"), v = i.value.trim();
    if (!v) return;
    i.value = "";
    post(D.chat, { content: v }).then(poll).catch(function () { i.value = v; });
  });
  function people(list) {
    var box = document.getElementById("people");
    while (box.firstChild) box.removeChild(box.firstChild);
    list.forEach(function (p) {
      var row = el("div", { cls: "rev" });
      row.appendChild(el("span", {}, (p.online ? "🟢 " : "⚪ ") + p.name + (p.role === "host" ? " (enseignant)" : "")));
      if (HOST && p.role !== "host" && LIVE) {
        var acts = el("span", { cls: "row" });
        [["can_draw", "✏️"], ["can_chat", "💬"], ["can_media", "🎙"]].forEach(function (k) {
          var b = el("button", { type: "button", cls: "btn sm " + (p[k[0]] ? "" : "ghost"), title: k[0] }, k[1]);
          b.addEventListener("click", function () { post(D.permission, { user_id: p.id, key: k[0], value: !p[k[0]] }).then(poll); });
          acts.appendChild(b);
        });
        var rm = el("button", { type: "button", cls: "btn sm danger", title: "Retirer" }, "✕");
        rm.addEventListener("click", function () { if (window.confirm("Retirer " + p.name + " de la séance ?")) post(D.permission, { user_id: p.id, key: "removed", value: true }).then(poll); });
        acts.appendChild(rm);
        row.appendChild(acts);
      }
      box.appendChild(row);
    });
  }

  /* ------------------------------------------------------------- synchronisation */
  var polling = false, timer = null;
  function poll() {
    if (polling) return Promise.resolve();
    polling = true;
    var url = D.state + "?op=" + st.op + "&msg=" + st.msg + "&sig=" + st.sig;
    return fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (s) {
        polling = false;
        if (!s) return;
        st.me = s.me; st.canDraw = s.can_draw; st.canChat = s.can_chat; st.canMedia = s.can_media;
        if (s.pages && s.pages.length) st.pages = s.pages;
        s.ops.forEach(function (o) {
          st.op = Math.max(st.op, o.seq);
          if (o.author === st.me && LIVE && st.loaded) return; // déjà affiché localement
          pageOps(o.page).push(o.op);
        });
        s.messages.forEach(function (m) { st.msg = Math.max(st.msg, m.seq); addMsg(m); });
        st.loaded = true;
        people(s.participants); st.people = s.participants;
        s.signals.forEach(function (g) { st.sig = Math.max(st.sig, g.seq); onSignal(g); });
        if (LIVE && !s.live) { LIVE = false; notice("La séance est terminée."); hangup(); }
        canvas.style.cursor = LIVE && st.canDraw ? "crosshair" : "default";
        render();
        if (LIVE) connectPeers();
      }).catch(function () { polling = false; });
  }
  function loop() { poll().then(function () { timer = setTimeout(loop, LIVE ? (local ? 1000 : 1500) : 0); if (!LIVE) clearTimeout(timer); }); }

  /* ------------------------------------------------------------- WebRTC (maillage) */
  var local = null, screenStream = null, peers = {}, ice = null;
  function iceServers() {
    if (ice) return Promise.resolve(ice);
    return fetch(D.ice, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); }).then(function (j) { ice = j.servers || []; return ice; })
      .catch(function () { ice = []; return ice; });
  }
  function sendSignal(to, kind, payload) { return post(D.signal, { to: to, kind: kind, payload: payload }).catch(function () {}); }
  function videoFor(id, name) {
    var box = document.getElementById("videos"), fig = document.getElementById("v-" + id);
    if (!fig) {
      fig = el("figure", { id: "v-" + id });
      var v = el("video", { autoplay: "", playsinline: "" });
      if (id === "me") v.muted = true;
      fig.appendChild(v); fig.appendChild(el("figcaption", {}, name));
      box.appendChild(fig);
    }
    return fig.querySelector("video");
  }
  function peer(id) {
    if (peers[id]) return peers[id];
    var pc = new RTCPeerConnection({ iceServers: ice || [] });
    peers[id] = pc;
    if (local) local.getTracks().forEach(function (t) { pc.addTrack(t, local); });
    pc.onicecandidate = function (e) {
      if (e.candidate) sendSignal(id, "ice", { candidate: e.candidate.candidate, sdpMid: e.candidate.sdpMid, sdpMLineIndex: e.candidate.sdpMLineIndex });
    };
    pc.ontrack = function (e) {
      var who = (st.people.filter(function (p) { return p.id === id; })[0] || {}).name || "Participant";
      videoFor(id, who).srcObject = e.streams[0];
    };
    pc.onconnectionstatechange = function () { if (pc.connectionState === "failed" || pc.connectionState === "closed") drop(id); };
    return pc;
  }
  function drop(id) {
    if (peers[id]) { try { peers[id].close(); } catch (e) {} delete peers[id]; }
    var f = document.getElementById("v-" + id); if (f) f.parentNode.removeChild(f);
  }
  function call(id) {
    var pc = peer(id);
    pc.createOffer().then(function (o) { return pc.setLocalDescription(o); })
      .then(function () { sendSignal(id, "offer", { type: "offer", sdp: pc.localDescription.sdp }); });
  }
  function connectPeers() {
    if (!local) return;
    st.people.forEach(function (p) {
      if (p.id !== st.me && p.online && p.can_media && !peers[p.id] && st.me < p.id) call(p.id); // l'identifiant le plus petit appelle
    });
  }
  function onSignal(g) {
    if (g.kind === "bye") {
      if (g.payload && g.payload.reason === "removed") { LIVE = false; hangup(); notice("Vous avez été retiré de la séance."); }
      else drop(g.from);
      return;
    }
    if (!local && g.kind === "offer") { notice("Un participant vous appelle : activez micro / caméra pour le voir et l'entendre."); }
    var pc = peer(g.from), p = g.payload || {};
    if (g.kind === "offer") {
      pc.setRemoteDescription({ type: "offer", sdp: p.sdp }).then(function () { return pc.createAnswer(); })
        .then(function (a) { return pc.setLocalDescription(a); })
        .then(function () { sendSignal(g.from, "answer", { type: "answer", sdp: pc.localDescription.sdp }); }).catch(function () {});
    } else if (g.kind === "answer") {
      pc.setRemoteDescription({ type: "answer", sdp: p.sdp }).catch(function () {});
    } else if (g.kind === "ice" && p.candidate) {
      pc.addIceCandidate({ candidate: p.candidate, sdpMid: p.sdpMid, sdpMLineIndex: p.sdpMLineIndex }).catch(function () {});
    }
  }
  function hangup() {
    Object.keys(peers).forEach(function (id) { sendSignal(id, "bye", {}); drop(id); });
    [local, screenStream].forEach(function (s) { if (s) s.getTracks().forEach(function (t) { t.stop(); }); });
    local = screenStream = null;
  }
  function show(id, yes) { var n = document.getElementById(id); if (n) n.classList.toggle("hidden", !yes); }
  on("media-on", function () {
    if (!st.canMedia) { notice("Micro et caméra désactivés par l'enseignant."); return; }
    if (!navigator.mediaDevices || !window.RTCPeerConnection) { notice("Votre navigateur ne permet pas l'audio / vidéo."); return; }
    iceServers().then(function () {
      return navigator.mediaDevices.getUserMedia({ audio: true, video: { width: 640, height: 480 } })
        .catch(function () { return navigator.mediaDevices.getUserMedia({ audio: true }); });
    }).then(function (s) {
      local = s; videoFor("me", "Moi").srcObject = s;
      show("media-on", false); show("mic", true); show("cam", s.getVideoTracks().length > 0); show("screen", !!navigator.mediaDevices.getDisplayMedia);
      Object.keys(peers).forEach(drop);
      connectPeers();
    }).catch(function () { notice("Accès au micro refusé."); });
  });
  on("mic", function () {
    var t = local && local.getAudioTracks()[0]; if (!t) return;
    t.enabled = !t.enabled; this.textContent = t.enabled ? "🎙 Couper le micro" : "🎙 Rétablir le micro";
  });
  on("cam", function () {
    var t = local && local.getVideoTracks()[0]; if (!t) return;
    t.enabled = !t.enabled; this.textContent = t.enabled ? "📷 Couper la caméra" : "📷 Rétablir la caméra";
  });
  on("screen", function () {
    var btn = this;
    if (screenStream) { stopScreen(); return; }
    navigator.mediaDevices.getDisplayMedia({ video: true }).then(function (s) {
      screenStream = s; var track = s.getVideoTracks()[0];
      Object.keys(peers).forEach(function (id) {
        var sender = peers[id].getSenders().filter(function (x) { return x.track && x.track.kind === "video"; })[0];
        if (sender) sender.replaceTrack(track);
      });
      videoFor("me", "Moi").srcObject = s;
      track.onended = stopScreen;
      btn.textContent = "🖥 Arrêter le partage";
    }).catch(function () {});
  });
  function stopScreen() {
    if (!screenStream) return;
    screenStream.getTracks().forEach(function (t) { t.stop(); });
    screenStream = null;
    var cam = local && local.getVideoTracks()[0];
    Object.keys(peers).forEach(function (id) {
      var sender = peers[id].getSenders().filter(function (x) { return x.track && x.track.kind === "video"; })[0];
      if (sender && cam) sender.replaceTrack(cam);
    });
    if (local) videoFor("me", "Moi").srcObject = local;
    var b = document.getElementById("screen"); if (b) b.textContent = "🖥 Partager l'écran";
  }
  window.addEventListener("pagehide", hangup);

  render();
  loop();
})();
