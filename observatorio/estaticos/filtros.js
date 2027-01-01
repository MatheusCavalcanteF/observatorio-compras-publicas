"use strict";

// Como na tabela: arredondar o valor binário para o par em empates exatos.
function arredondar(valor, casas) {
  if (Math.abs(valor) >= 1e21) return String(valor);
  const texto = valor.toFixed(casas);
  const fim = +texto.slice(-1);
  const empate = /^50*$/.test(valor.toFixed(60).split(".")[1]?.slice(casas));
  return empate && fim % 2 ? texto.slice(0, -1) + (fim - 1) : texto;
}

// O JSON já vem em ordem de preço. Filtrar preserva essa ordem para os quantis.
function interpolar(linhas, fracao) {
  const pos = (linhas.length - 1) * fracao;
  const i = Math.floor(pos), menor = linhas[i][0], maior = linhas[Math.ceil(pos)][0];
  return menor + (maior - menor) * (pos - i);
}
function quantil(linhas, fracao = 0.5) {
  const valor = interpolar(linhas, fracao);
  const numero = +arredondar(valor, 6) || +valor.toExponential(6);
  if (numero >= 1e15 || +arredondar(numero, 6) === 0) {
    let [base, expoente] = numero.toExponential(2).split("e");
    if (/^\d\.\d[02468]50*e/.test(numero.toExponential(60))) base = numero.toExponential(60).slice(0, 4);
    const potencia = String(+expoente).replace(/./g, c => "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"["-0123456789".indexOf(c)]);
    return "R$ " + base.replace(".", ",") + " × 10" + potencia;
  }
  if (numero < 0.0001) return "R$ " + String(numero).replace(".", ",");
  const [inteiro, parte] = arredondar(numero, numero < 1 ? 4 : 2).split(".");
  return "R$ " + inteiro.replace(/\B(?=(\d{3})+(?!\d))/g, ".") + "," + parte.replace(/0+$/, "").padEnd(2, "0");
}

function indicadores(linhas, {regiao, de, ate, minimo, maximo, orgao}, limites) {
  if ((de && ate && de > ate) || (minimo !== "" && maximo !== "" && +minimo > +maximo)) {
    return "Confira a ordem dos limites de data e quantidade.";
  }
  const estados = regiao.split(" ");
  const recorte = linhas.filter(([, uf, data, qtd]) =>
    (!regiao || estados.includes(uf)) && (!de || (data && data >= de)) && (!ate || (data && data <= ate)) &&
    (minimo === "" || (qtd !== null && qtd >= +minimo)) && (maximo === "" || (qtd !== null && qtd <= +maximo)));
  if (!recorte.length) return "Nenhum preço encontrado. Amplie o recorte.";
  let resumo = "Preços no recorte: " + recorte.length + ". Mediana: " + quantil(recorte) + ". ";
  if (recorte.length >= limites.quartis) {
    resumo += "Metade dos preços fica entre " + quantil(recorte, 0.25) + " e " + quantil(recorte, 0.75) + ". ";
    if (interpolar(recorte, 0.75) > limites.faixa * interpolar(recorte, 0.25)) {
      resumo += "A faixa é larga, e o recorte pode juntar unidades ou produtos diferentes. ";
    }
  }
  if (!orgao) return resumo;
  const proprios = recorte.filter(l => l[4] === orgao);
  if (!proprios.length) return resumo + "O órgão escolhido não tem preços comparáveis neste recorte.";
  const [, , , , , esfera, uf] = proprios[0];
  const base = resumo + "Mediana do órgão (" + proprios.length + "): " + quantil(proprios) + ". ";
  if (!esfera) return base + "Sem pares suficientes. A esfera do órgão é desconhecida.";
  const outros = recorte.filter(l => l[4] && l[4] !== orgao && l[5] === esfera && l[6] !== "EX");
  for (const local of uf ? [uf, null] : [null]) {
    const pares = local ? outros.filter(l => l[6] === local) : outros;
    const n = new Set(pares.map(l => l[4])).size;
    if (n >= limites.pares && pares.length >= limites.precos) {
      const onde = local ? "na mesma UF" : "no Brasil";
      const dispersos = interpolar(pares, 0.75) > limites.faixa * interpolar(pares, 0.25);
      return base + "Mediana dos pares da mesma esfera " + onde + " dentro do recorte: " + quantil(pares) +
        " (" + n + " órgãos, " + pares.length + " preços)." + (dispersos ? " Os preços dos pares variam muito." : "");
    }
  }
  return base + "Sem pares suficientes. São necessários " + limites.pares + " outros órgãos da mesma esfera e " +
    limites.precos + " preços comparáveis.";
}

function semAcento(texto) {
  return String(texto).normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

// Só os valores da descrição do catálogo: "PNEU, MATERIAL CARCAÇA: LONA AÇO , DIMENSÕES: 175/70 R13" vira "LONA AÇO, 175/70 R13".
function resumida(descricao, material) {
  const nome = (material || "") + ",";
  const resto = descricao.startsWith(nome) ? descricao.slice(nome.length) : descricao;
  return resto.replace(/(^|,)\s*[^,:]+:\s*/g, "$1 ").replace(/\s+,/g, ",").trim();
}

function contar(quantos) {
  return quantos.toLocaleString("pt-BR") + (quantos === 1 ? " preço" : " preços");
}

// Um produto por código do catálogo, com as unidades dele. Os dois vêm do que tem mais preços para o que tem menos.
function produtos({nome, codigos, filtros}) {
  const por = new Map();
  for (const [codigo, unidade, linhas] of filtros) {
    if (!por.has(codigo)) por.set(codigo, {codigo, precos: 0, unidades: []});
    const produto = por.get(codigo);
    produto.precos += linhas.length;
    produto.unidades.push({unidade, linhas});
  }
  for (const {codigo, descricao, unidades} of codigos) {
    const produto = por.get(codigo);
    if (!produto) continue;  // o código não tem preço comparável
    produto.descricao = descricao || "";
    for (const u of produto.unidades) Object.assign(u, {patamares: unidades.find(r => r.unidade === u.unidade)?.patamares});
  }
  const lista = Array.from(por.values());
  for (const p of lista) {
    p.unidades.sort((a, b) => b.linhas.length - a.linhas.length);
    const curta = resumida(p.descricao, nome);
    p.rotulo = p.codigo + " (" + contar(p.precos) + ")" + (curta ? ": " + curta : "");
    p.texto = semAcento(p.codigo + " " + p.descricao);
  }
  return lista.sort((a, b) => b.precos - a.precos || a.codigo - b.codigo);
}

// Todas as palavras digitadas precisam aparecer no código ou na descrição.
function procurar(lista, digitado) {
  const palavras = semAcento(digitado).split(/\s+/).filter(Boolean);
  return lista.filter(p => palavras.every(palavra => p.texto.includes(palavra)));
}

function explicar(produto, {unidade, patamares}) {
  const texto = "Escolhido: " + (produto.descricao || "código " + produto.codigo) + ". Unidade: " + unidade + ".";
  if (!patamares) return texto;
  const {baixo, alto} = patamares;
  return texto + " Este grupo tem dois patamares de preço: " + contar(baixo.precos) + " em torno de " + quantil([[baixo.mediana]]) + " e " +
    alto.precos.toLocaleString("pt-BR") + " em torno de " + quantil([[alto.mediana]]) + ". A mediana pode juntar os dois.";
}

function prepararFiltros(painel) {
  const form = painel.querySelector("form"), saida = painel.querySelector('[role="status"]');
  const escolhido = painel.querySelector("#escolhido");
  const {procura, produto, unidade, orgao} = form.elements;
  let carregado = false, carregando = false;
  painel.hidden = false;
  painel.addEventListener("toggle", async function carregar() {
    if (!painel.open || carregado || carregando) return;
    carregando = true;
    saida.textContent = "Carregando filtros...";
    try {
      const resposta = await fetch("../dados/pdm/" + painel.dataset.pdm + ".json");
      if (!resposta.ok) throw new Error();
      const material = await resposta.json();
      if (!Array.isArray(material.filtros) || !material.filtros.length) throw new Error();
      const todos = produtos(material);
      let achados = [];
      function listarProdutos() {
        const antes = achados[produto.selectedIndex];
        achados = procurar(todos, procura.value);
        produto.replaceChildren(...achados.map((p, i) => new Option(p.rotulo, i)));
        produto.disabled = unidade.disabled = orgao.disabled = !achados.length;
        if (!achados.length) {
          unidade.replaceChildren();
          orgao.replaceChildren();
          return;
        }
        const mantido = achados.indexOf(antes);
        produto.selectedIndex = Math.max(mantido, 0);
        if (mantido < 0) listarUnidades();
      }
      function listarUnidades() {
        const {unidades} = achados[produto.selectedIndex];
        unidade.replaceChildren(...unidades.map((u, i) => new Option(u.unidade + " (" + contar(u.linhas.length) + ")", i)));
        unidade.selectedIndex = 0;
        listarOrgaos();
      }
      function listarOrgaos() {
        const {linhas} = achados[produto.selectedIndex].unidades[unidade.selectedIndex];
        const codigos = new Set(linhas.map(l => l[4]).filter(u => typeof u === "string"));
        orgao.replaceChildren(new Option("Sem comparação", ""), ...Array.from(codigos).sort().map(u => new Option(u, u)));
      }
      function calcular() {
        if (!achados.length) {
          escolhido.textContent = "";
          saida.textContent = "Nenhum produto com esse texto. Tente menos palavras ou o código do catálogo.";
          return;
        }
        const qual = achados[produto.selectedIndex], grupo = qual.unidades[unidade.selectedIndex];
        escolhido.textContent = explicar(qual, grupo);
        saida.textContent = form.checkValidity() ?
          indicadores(grupo.linhas, Object.fromEntries(new FormData(form)), painel.dataset) : "Confira os valores preenchidos.";
      }
      function recomecar() {
        achados = [];
        listarProdutos();
        calcular();
      }
      recomecar();
      form.addEventListener("input", ({target}) => {
        if (target === procura) listarProdutos();
        else if (target === produto) listarUnidades();
        else if (target === unidade) listarOrgaos();
        calcular();
      });
      form.addEventListener("submit", e => e.preventDefault());
      form.addEventListener("reset", () => setTimeout(recomecar, 0));
      form.hidden = false;
      carregado = true;
      painel.removeEventListener("toggle", carregar);
    } catch {
      saida.textContent = "Não foi possível carregar os filtros. Feche e abra de novo, recarregue a página ou consulte as tabelas abaixo.";
    } finally {
      carregando = false;
    }
  });
}

if (typeof document !== "undefined") document.querySelectorAll(".filtros").forEach(prepararFiltros);
