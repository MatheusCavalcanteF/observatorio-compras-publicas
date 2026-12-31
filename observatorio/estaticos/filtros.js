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

function prepararFiltros(painel) {
  const form = painel.querySelector("form"), saida = painel.querySelector('[role="status"]');
  const {grupo, orgao} = form.elements;
  let carregado = false, carregando = false;
  painel.hidden = false;
  painel.addEventListener("toggle", async function carregar() {
    if (!painel.open || carregado || carregando) return;
    carregando = true;
    saida.textContent = "Carregando filtros...";
    try {
      const resposta = await fetch("../dados/pdm/" + painel.dataset.pdm + ".json");
      if (!resposta.ok) throw new Error();
      const {filtros} = await resposta.json();
      if (!Array.isArray(filtros) || !filtros.length) throw new Error();
      grupo.replaceChildren();
      filtros.forEach(([codigo, unidade], i) => grupo.add(new Option(codigo + " · " + unidade, i)));
      function atualizar(evento) {
        const linhas = filtros[grupo.selectedIndex][2];
        if (!evento || evento.target === grupo) {
          orgao.replaceChildren(new Option("Sem comparação", ""));
          const codigos = new Set(linhas.map(l => l[4]).filter(u => typeof u === "string"));
          Array.from(codigos).sort().forEach(u => orgao.add(new Option(u, u)));
        }
        saida.textContent = form.checkValidity() ?
          indicadores(linhas, Object.fromEntries(new FormData(form)), painel.dataset) : "Confira os valores preenchidos.";
      }
      atualizar();
      form.addEventListener("input", atualizar);
      form.addEventListener("submit", e => e.preventDefault());
      form.addEventListener("reset", () => setTimeout(atualizar, 0));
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
