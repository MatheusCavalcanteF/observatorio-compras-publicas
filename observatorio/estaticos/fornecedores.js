// Filtro da lista de fornecedores. Sem script, a lista inteira continua na página. Nada digitado aqui sai do navegador.
(function () {
  "use strict";
  var MENOR_CNPJ = 3;  // com menos caracteres que isto, o que foi digitado é procurado como palavra
  var campo = document.getElementById("busca"), situacao = document.getElementById("situacao"),
    caixa = document.getElementById("caixa-de-busca"), lista = document.getElementById("lista-de-fornecedores"), espera = null;
  if (!campo || !situacao || !caixa || !lista) { return; }

  // Só letras e algarismos, com um espaço antes de cada palavra.
  function comparavel(texto) {
    return " " + String(texto || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  }

  function junto(texto) { return comparavel(texto).replace(/ /g, ""); }

  // O CNPJ pode ser numérico ou alfanumérico, com ou sem pontuação e prefixo "CNPJ".
  function pareceCnpj(digitado, seguido) {
    var comPrefixo = /^cnpj[\s:.-]/i.test(digitado),
      semPrefixo = digitado.replace(/^cnpj[\s:.-]*/i, ""),
      digitos = seguido.replace(/[^0-9]/g, "").length,
      pontuacaoInterna = /[a-z0-9][./-][a-z0-9]/i.test(semPrefixo);
    if (seguido.length < MENOR_CNPJ || !/^[a-z0-9./-]+$/i.test(semPrefixo)) { return false; }
    return digitos >= MENOR_CNPJ || comPrefixo ||
      (digitos >= 1 && (pontuacaoInterna || seguido.length >= 4)) ||
      pontuacaoInterna;
  }

  // A primeira célula tem a razão social e, em letra menor, o CNPJ. As outras são contagens e ficam fora do filtro.
  var linhas = Array.prototype.map.call(lista.querySelectorAll("tbody tr"), function (linha) {
    var celula = linha.cells[0], pequeno = celula.querySelector("small"), documento = pequeno ? pequeno.textContent : "";
    return { linha: linha, texto: comparavel(celula.textContent.replace(documento, "")), cnpj: junto(documento.replace("CNPJ", "")) };
  });
  if (!linhas.length) { return; }

  // O CNPJ vale do começo, com ou sem pontuação. No nome, cada palavra digitada precisa começar uma palavra dele.
  function filtrar() {
    var digitado = campo.value.trim(), quantas = 0, seguido = junto(digitado.replace(/^cnpj[\s:.-]*/i, "")),
      buscarCnpj = pareceCnpj(digitado, seguido),
      palavras = comparavel(digitado).split(" ").filter(Boolean).map(function (palavra) { return " " + palavra; });
    if (digitado || location.search) {
      var endereco = (digitado ? "?q=" + encodeURIComponent(digitado) : location.pathname) + (location.hash || "");
      try { history.replaceState(null, "", endereco); } catch (erro) { /* endereço local não aceita, só não compartilha */ }
    }
    linhas.forEach(function (item) {
      var casa = (buscarCnpj && item.cnpj.indexOf(seguido) === 0) ||
        palavras.every(function (palavra) { return item.texto.indexOf(palavra) >= 0; });
      item.linha.hidden = !casa;
      quantas += casa ? 1 : 0;
    });
    if (!palavras.length) { situacao.textContent = ""; return; }
    situacao.textContent = quantas === 0 ? "Nenhum fornecedor com nome tem essas palavras ou esse CNPJ. Quem fica sem nome não está na lista." :
      quantas === 1 ? "1 fornecedor" : quantas.toLocaleString("pt-BR") + " fornecedores";
  }

  caixa.hidden = false;
  campo.value = new URLSearchParams(location.search).get("q") || "";
  campo.addEventListener("input", function () {
    clearTimeout(espera);
    espera = setTimeout(filtrar, 120);
  });
  if (campo.value) { filtrar(); }
}());
