// Abre o grupo apontado pelo endereço, e põe no endereço o grupo que a pessoa abriu.
(function () {
  "use strict";
  function abrirDoEndereco() {
    var alvo = null;
    try { alvo = document.getElementById(decodeURIComponent(location.hash.slice(1))); } catch (erro) { alvo = null; }
    if (alvo && alvo.tagName === "DETAILS") {
      alvo.open = true;
      alvo.scrollIntoView();
    }
  }
  document.querySelectorAll("details.grupo > summary").forEach(function (resumo) {
    resumo.addEventListener("click", function () {
      var grupo = resumo.parentElement;
      if (!grupo.open) { try { history.replaceState(null, "", "#" + grupo.id); } catch (erro) { /* só não compartilha */ } }
    });
  });
  window.addEventListener("hashchange", abrirDoEndereco);
  abrirDoEndereco();
}());
