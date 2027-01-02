"""Rodada mensal, `.github/workflows/mensal.yml`: as entradas que quem dispara à mão teria de procurar e a conferência da troca.

A rodada coleta de novo, inteiras, as classes que estão no ar, e troca tudo de uma vez. Coletar só as compras novas não serve: a fonte
corrige e acrescenta registros de meses passados, e um fornecedor muda de situação no cadastro.

- CLASSES: as da versão mais nova, lidas de `acervo-classes.json`, um dos anexos dela. Classe nova entra por um disparo manual do
  Publicar e passa a fazer parte das rodadas seguintes sozinha;
- RELEASE_ANTERIOR: a tag dessa versão, de onde vêm o histórico de novidades e a comparação que para a rodada se uma classe encolher;
- MES_CNPJ: o último mês que a Receita publicou inteiro;
- TAG_RELEASE: `dados-` e o dia, em UTC, com `-2`, `-3` e assim por diante se a tag já existe.

Uma versão feita com pedidos de retirada para aqui, antes de qualquer pedido: o arquivo deles não existe no runner.

O fluxo deixa numa pasta a tag (`versao.txt`), as tags que já existem (`tags.txt`, uma por linha) e o anexo. Este programa confere tudo e
acrescenta as entradas, no formato `nome=valor`, ao arquivo que o runner indica em GITHUB_OUTPUT. Nenhum valor sai sem passar pela forma
que o Publicar exige, e a mensagem de erro não mostra o que veio.

Depois que o site e a versão nova foram ao ar, `conferir-troca` diz se a anterior pode ser apagada, na saída `apagar`. Ela só pode se
nenhuma classe ficou com menos registros, nem um a menos. O limite de 5% do Publicar decide se a versão nova entra; este decide se a
anterior sai, e não dá para desfazer. A nova já traz tudo o que a fonte informa, e a anterior continuaria mostrando o nome de quem
deixou de aparecer.

Rodar: python -m observatorio.mensal entradas build/no-ar
       python -m observatorio.mensal conferir-troca build/anterior build/nova
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Collection, Mapping
from datetime import datetime, timezone
from pathlib import Path

from investigacao import coleta
from investigacao import m14_arquivos_do_cnpj as m14
from observatorio import acervo, cnpj, coletar, exportar, publicar

CONTAGEM = coletar.RAIZ / "dados" / "cnpj" / "listagem_mensal"  # só a conta de requisições; nada é baixado


class EntradaInvalida(ValueError):
    """A versão no ar não serve de base, ou a pasta não tem o que o fluxo devia ter deixado."""


def _ler_texto(caminho: Path) -> str:
    try:
        return caminho.read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise EntradaInvalida(f"{caminho.name} não pôde ser lido") from None


def tag_do_dia(dia: str, existentes: Collection[str]) -> str:
    """A primeira tag livre do dia. Uma segunda rodada no mesmo dia não substitui a primeira."""
    tag, vez = f"dados-{dia}", 1
    while tag in existentes:
        vez += 1
        tag = f"dados-{dia}-{vez}"
    return tag


def da_versao(pasta: Path) -> tuple[str, tuple[int, ...]]:
    """A tag da versão no ar e as classes dela."""
    tag = _ler_texto(pasta / "versao.txt").removesuffix("\n")
    if not publicar.tag_valida(tag):
        raise EntradaInvalida("versao.txt não traz uma tag")
    if coletar.feita_com_retiradas(pasta):
        raise EntradaInvalida("A versão no ar foi feita com pedidos de retirada, e o arquivo deles não existe aqui. Rode a coleta e a "
                              "geração na máquina que o tem, com --retiradas")
    origens, _ = acervo._ler_classes(coletar._ler_objeto(pasta / acervo.CLASSES, coletar.ReleaseInvalido, acervo.CLASSES))
    if not origens:
        raise EntradaInvalida("A versão no ar não tem nenhuma classe")
    return tag, tuple(sorted(origens))


def montar(pasta: Path, mes: str, agora: datetime) -> dict[str, str]:
    """As entradas do Publicar, todas em texto."""
    tag, classes = da_versao(pasta)
    existentes = {linha.removeprefix("refs/tags/") for linha in _ler_texto(pasta / "tags.txt").splitlines()} | {tag}
    return {"classes": " ".join(map(str, classes)), "mes_cnpj": mes, "release_anterior": tag,
            "tag_release": tag_do_dia(agora.strftime("%Y-%m-%d"), existentes)}


def _mes_com_espera() -> str:
    """O mês do cadastro. Se a Receita não responde, espera e tenta de novo, como os passos do Publicar."""
    def avisar(linha: str) -> None:
        print(linha, file=sys.stderr, flush=True)
    for pausa in (*publicar.PAUSAS, None):
        try:
            return cnpj.mes_mais_novo(cnpj.novo_coletor(CONTAGEM), avisar)
        except m14.ReceitaForaDoAr as erro:
            if pausa is None:
                raise
            avisar(f"{erro}. A busca roda de novo sozinha em {pausa} segundos.")
            time.sleep(pausa)


def encolheram(anterior: Path, nova: Path) -> dict[int, dict[str, int]]:
    """Registros, antes e agora, de cada classe que tem menos na versão nova. Sem nenhuma, a anterior pode ser apagada.

    A nova é conferida inteira, como veio do GitHub, e precisa ter sido feita sobre esta anterior, pelo SHA-256 que ela guarda. Da
    anterior, que a rodada conferiu antes de coletar, bastam o índice e as classes.
    """
    indice = coletar._ler_objeto(anterior / coletar.INDICE, coletar.ReleaseInvalido, f"O índice {coletar.INDICE} da versão anterior")
    declarado = coletar._arquivos_declarados(indice, "arquivo").get(acervo.CLASSES)
    if declarado is None or not (anterior / acervo.CLASSES).is_file():
        raise EntradaInvalida(f"A versão anterior não tem {acervo.CLASSES}")
    coletar._conferir_arquivo(anterior / acervo.CLASSES, declarado)
    base = coletar.verificar_release(nova).get("versao_anterior")
    if not isinstance(base, dict) or base.get("sha256") != exportar.sha256(anterior / coletar.INDICE):
        raise EntradaInvalida("A versão nova não foi feita sobre esta anterior")
    de_antes, de_agora = (acervo._ler_classes(coletar._ler_objeto(pasta / acervo.CLASSES, coletar.ReleaseInvalido, acervo.CLASSES))[0]
                          for pasta in (anterior, nova))
    contagens = {}
    for classe, origem in sorted(de_antes.items()):
        # Classe que a anterior só tinha por código conta também. Se as duas contas se repetirem, o erro é para o lado de não apagar.
        antes = sum(origem.totais_por_pdm.values()) + sum(origem.totais_por_codigo.values())
        agora = sum(de_agora[classe].totais_por_pdm.values()) if classe in de_agora else 0
        if agora < antes:
            contagens[classe] = {"antes": antes, "agora": agora}
    return contagens


def _conferir_troca(anterior: Path, nova: Path) -> dict[str, str]:
    menores = encolheram(anterior, nova)
    if menores:  # o runner mostra a linha como aviso na página da rodada
        print("::warning::A versão anterior não foi apagada, porque a nova tem menos registros em alguma classe: "
              + "; ".join(f"{classe}, de {c['antes']} para {c['agora']}" for classe, c in menores.items()))
    return {"apagar": "false" if menores else "true"}


def _entradas(pasta: Path) -> dict[str, str]:
    da_versao(pasta)  # antes da rede
    return montar(pasta, _mes_com_espera(), datetime.now(timezone.utc))


def main(argumentos: list[str] | None = None, ambiente: Mapping[str, str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m observatorio.mensal", description=__doc__.splitlines()[0])
    comandos = leitor.add_subparsers(dest="comando", required=True)
    e = comandos.add_parser("entradas", help="monta as entradas do Publicar (pede a listagem à Receita)")
    e.add_argument("pasta", type=Path, help="pasta com versao.txt, tags.txt e acervo-classes.json da versão no ar")
    t = comandos.add_parser("conferir-troca", help="diz se a versão anterior pode ser apagada (sem rede)")
    t.add_argument("anterior", type=Path, help="pasta com release-manifesto.json e acervo-classes.json da versão anterior")
    t.add_argument("nova", type=Path, help="pasta com todos os anexos da versão nova, baixados do GitHub")
    opcoes = leitor.parse_args(argumentos)
    saida = (os.environ if ambiente is None else ambiente).get("GITHUB_OUTPUT")
    try:
        valores = _entradas(opcoes.pasta) if opcoes.comando == "entradas" else _conferir_troca(opcoes.anterior, opcoes.nova)
    except (EntradaInvalida, coletar.ReleaseInvalido, coletar.PedidoInvalido, cnpj.CadastroInvalido, coleta.ErroDeColeta,
            exportar.ConciliacaoAberta, exportar.DadoPessoalNaSaida) as erro:
        print(f"Rodada mensal recusada: {erro}", file=sys.stderr)
        return coletar.SAIDA_RETOMAVEL if isinstance(erro, m14.ReceitaForaDoAr) else coletar.SAIDA_ERRO
    print(json.dumps(valores, ensure_ascii=False, indent=1))
    if saida:
        with open(saida, "a", encoding="utf-8", newline="\n") as arquivo:
            arquivo.writelines(f"{nome}={valor}\n" for nome, valor in valores.items())
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
