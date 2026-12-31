// Busca de materiais no índice já publicado. Nada digitado aqui sai do navegador.
(function () {
  "use strict";
  var LIMITE = 30;
  var campo = document.getElementById("busca"), lista = document.getElementById("achados"),
    situacao = document.getElementById("situacao"), materiais = null, espera = null;
  if (!campo || !lista || !situacao) { return; }

  function comparavel(texto) {
    return String(texto || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  }

  // Sem o nome na fonte, o código fica no lugar dele, como nas páginas.
  function preparar(material) {
    var nome = String(material.nome || "Material " + material.pdm),
      classe = String(material.nome_da_classe || "Classe " + material.classe);
    return {
      pdm: String(material.pdm), nome: nome, classe: classe,
      registros: Number(material.registros) || 0,
      nomeComparavel: comparavel(nome),
      texto: comparavel(nome + " " + classe),
      codigos: (material.codigos || []).map(String)
    };
  }

  // Todas as palavras precisam aparecer no nome ou na classe; número vale pelo código inteiro.
  function casa(material, palavras) {
    return palavras.every(function (palavra) {
      return material.texto.indexOf(palavra) >= 0 || material.pdm === palavra || material.codigos.indexOf(palavra) >= 0;
    });
  }

  function item(material) {
    var li = document.createElement("li"), a = document.createElement("a"), nome = document.createElement("strong"),
      resto = document.createElement("span");
    a.href = "material/" + material.pdm + ".html";
    nome.textContent = material.nome;
    resto.textContent = material.classe + ", " + material.registros.toLocaleString("pt-BR") +
      (material.registros === 1 ? " registro" : " registros");
    a.append(nome, resto);
    li.append(a);
    return li;
  }

  function mostrar() {
    var digitado = campo.value.trim(), palavras = comparavel(digitado).split(/\s+/).filter(Boolean);
    if (digitado || location.search) {
      var endereco = (digitado ? "?q=" + encodeURIComponent(digitado) : location.pathname) + (location.hash || "");
      try { history.replaceState(null, "", endereco); } catch (erro) { /* endereço local não aceita, só não compartilha */ }
    }
    lista.replaceChildren();
    if (!palavras.length) { situacao.textContent = ""; return; }
    var achados = materiais.filter(function (material) { return casa(material, palavras); });
    achados.sort(function (a, b) {
      var inicio = (b.nomeComparavel.indexOf(palavras[0]) === 0) - (a.nomeComparavel.indexOf(palavras[0]) === 0);
      return inicio || b.registros - a.registros || a.nome.localeCompare(b.nome, "pt-BR");
    });
    achados.slice(0, LIMITE).forEach(function (material) { lista.append(item(material)); });
    if (!achados.length) {
      situacao.textContent = "Nenhum material desta carga tem esse nome ou código. Tente uma palavra só, como o nome do produto.";
    } else if (achados.length > LIMITE) {
      situacao.textContent = achados.length + " materiais; aparecem os " + LIMITE + " primeiros. Escreva mais uma palavra para reduzir.";
    } else {
      situacao.textContent = achados.length === 1 ? "1 material" : achados.length + " materiais";
    }
  }

  function carregar() {
    fetch("dados/indice.json").then(function (resposta) {
      if (!resposta.ok) { throw new Error("índice indisponível"); }
      return resposta.json();
    }).then(function (indice) {
      materiais = indice.materiais.filter(function (material) { return /^[0-9]{1,10}$/.test(material.pdm); }).map(preparar);
      mostrar();
    }).catch(function () {
      situacao.textContent = "A busca não carregou. Use a lista de materiais, no menu.";
    });
  }

  document.getElementById("caixa-de-busca").hidden = false;
  campo.value = new URLSearchParams(location.search).get("q") || "";
  campo.addEventListener("input", function () {
    clearTimeout(espera);
    espera = setTimeout(function () { if (materiais) { mostrar(); } }, 120);
  });
  carregar();
}());
