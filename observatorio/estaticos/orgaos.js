// Filtro da tabela de órgãos. Sem script, a tabela inteira continua na página. Nada digitado aqui sai do navegador.
(function () {
  "use strict";
  var COLUNAS_COM_TEXTO = 4;  // nome com o código, esfera, UF e município; as outras são contagens
  var campo = document.getElementById("busca"), situacao = document.getElementById("situacao"),
    caixa = document.getElementById("caixa-de-busca"), espera = null;
  if (!campo || !situacao || !caixa) { return; }

  // Só letras e algarismos, com um espaço antes de cada palavra.
  function comparavel(texto) {
    return " " + String(texto || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  }

  function textoDa(linha) {
    var partes = [];
    Array.prototype.slice.call(linha.cells, 0, COLUNAS_COM_TEXTO).forEach(function (celula) {
      var textos = document.createTreeWalker(celula, NodeFilter.SHOW_TEXT);
      while (textos.nextNode()) { partes.push(textos.currentNode.data); }
    });
    return comparavel(partes.join(" "));
  }

  var linhas = Array.prototype.map.call(document.querySelectorAll("main tbody tr"), function (linha) {
    return { linha: linha, texto: textoDa(linha) };
  });
  if (!linhas.length) { return; }

  // Cada palavra digitada precisa começar uma palavra da linha. No meio dela não vale: "SP" acharia todo hospital.
  function filtrar() {
    var digitado = campo.value.trim(), quantas = 0,
      palavras = comparavel(digitado).split(" ").filter(Boolean).map(function (palavra) { return " " + palavra; });
    if (digitado || location.search) {
      var endereco = (digitado ? "?q=" + encodeURIComponent(digitado) : location.pathname) + (location.hash || "");
      try { history.replaceState(null, "", endereco); } catch (erro) { /* endereço local não aceita, só não compartilha */ }
    }
    linhas.forEach(function (item) {
      var casa = palavras.every(function (palavra) { return item.texto.indexOf(palavra) >= 0; });
      item.linha.hidden = !casa;
      quantas += casa ? 1 : 0;
    });
    if (!palavras.length) { situacao.textContent = ""; return; }
    situacao.textContent = quantas === 0 ? "Nenhum órgão com página tem essas palavras no nome, no código ou no lugar." :
      quantas === 1 ? "1 órgão" : quantas.toLocaleString("pt-BR") + " órgãos";
  }

  caixa.hidden = false;
  campo.value = new URLSearchParams(location.search).get("q") || "";
  campo.addEventListener("input", function () {
    clearTimeout(espera);
    espera = setTimeout(filtrar, 120);
  });
  if (campo.value) { filtrar(); }
}());
