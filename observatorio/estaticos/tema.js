// Tema claro e escuro. Sem escolha guardada, vale a preferência do sistema.
(function () {
  "use strict";
  var raiz = document.documentElement, guardado = null;
  try { guardado = localStorage.getItem("tema"); } catch (erro) { guardado = null; }
  if (guardado === "dark" || guardado === "light") { raiz.setAttribute("data-theme", guardado); }

  function escuro() {
    var escolhido = raiz.getAttribute("data-theme");
    return escolhido ? escolhido === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  }

  document.addEventListener("DOMContentLoaded", function () {
    var botao = document.getElementById("tema");
    if (!botao) { return; }
    function rotular() { botao.textContent = escuro() ? "Usar tema claro" : "Usar tema escuro"; }
    botao.hidden = false;
    rotular();
    botao.addEventListener("click", function () {
      var novo = escuro() ? "light" : "dark";
      raiz.setAttribute("data-theme", novo);
      rotular();
      try { localStorage.setItem("tema", novo); } catch (erro) { /* sem armazenamento, só não lembra */ }
    });
  });
}());
