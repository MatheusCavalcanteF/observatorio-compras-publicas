"""Gera a primeira versão inteira a partir do que já está em disco. Não usa a rede.

Lê os registros da pesquisa de preços que as medições 5 e 6 deixaram em `dados/cache/` e o cadastro do
CNPJ em `dados/cnpj/`. Um registro que falte no cache interrompe a geração em vez de ir buscar na fonte.
Com --coleta, os registros vêm de uma pasta de `coletar.py` já terminada. Com --cnpj, o cadastro vem de uma
pasta mensal preparada por `cnpj.py`, que cobre qualquer coleta; fornecedor fora do índice dela interrompe a
geração. Com --sem-cadastro, o cadastro não é lido e nenhum fornecedor sai com nome: é a saída para quando
os arquivos do CNPJ não estão disponíveis.

Com --base-release, as classes que a coleta não pediu são mantidas da pasta de anexos de uma versão anterior, e
o site sai com as duas partes (`acervo.py`). A pasta é conferida inteira antes de qualquer outra leitura. O cadastro
precisa cobrir também quem tem nome nas classes mantidas: quem ele não exibe mais perde o nome nelas.

Com --retiradas, os pedidos de um arquivo local tiram o nome de fornecedores e de registros (`retiradas.py`). O
arquivo é lido antes de tudo, e nada dele aparece em mensagem, nas medidas ou no site.

Com --ipca, a série baixada por `ipca.py` corrige os preços para o último mês dela, nas páginas dos materiais, no CSV e na
comparação entre órgãos. O preço da compra continua em todo lugar, e a conciliação é feita só com ele. Sem --ipca, o site sai
só com os valores da época. `preparar-release` não precisa da série: os anexos não têm nada dela.

Com --anp, os resumos de preço de bomba gravados por `referencias.py` aparecem ao lado das compras de quatro códigos de combustível. A
comparação usa o preço da época dos dois lados, com ou sem --ipca, e nada mais muda no site. `preparar-release` também não precisa dela.

Cada geração acrescenta uma entrada ao histórico de novidades, que vem da versão anterior (`novidades.py`), e monta o `feed.xml`. Com
--url-base, o endereço público do site, os links e os identificadores do feed são absolutos, as páginas dizem aos buscadores o endereço
oficial delas e a prévia do link, e saem o `sitemap.xml` e a `404.html`. Sem ele, os links do feed são relativos e o resto não sai.

O site é montado numa pasta temporária ao lado da saída. Só depois de a conciliação fechar, de a
varredura não achar dado de fornecedor mascarado e de o tamanho caber no teto ele toma o lugar da
versão anterior. Se algo falha, a versão anterior continua como estava. As fichas de onde saem as páginas de órgão e de
fornecedor ficam em outra pasta temporária, apagada no fim.

A pasta de saída precisa ser nova, estar vazia ou ter só um site gerado aqui: com qualquer outro arquivo ao lado, nada é trocado. Ela
também não pode ser um link, a raiz do disco, conter o repositório nem se misturar com uma das entradas.

As medidas da geração vão para um arquivo fora da pasta do site, só com contagens.

Rodar: python -m observatorio.gerar [--saida build/fase1] [--teto-mb 800] [--coleta pasta] [--cnpj pasta | --sem-cadastro]
                                    [--base-release pasta] [--retiradas arquivo] [--ipca arquivo] [--anp arquivo]
                                    [--url-base https://...] [--responsavel texto] [--verificacao-google codigo]
Ver:   python -m http.server 8000 --directory build/fase1
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from observatorio import acervo, coletar, exportar, fornecedores, ipca, novidades, precos, referencias, retiradas, site
from observatorio.retiradas import NENHUMA, Retiradas

SAIDA = Path(__file__).resolve().parent.parent / "build" / "fase1"
# O que `site.gerar_site` e `exportar.gravar_dados` põem no topo da pasta, além dos arquivos de `site.ESTATICOS`.
ARQUIVOS_NO_TOPO = frozenset({"index.html", "materiais.html", "orgaos.html", "fornecedores.html", "qualidade.html",
                              "dados.html", "metodologia.html", "feed.xml"})
ARQUIVOS_COM_ENDERECO = frozenset({"sitemap.xml", "404.html"})  # só com --url-base
SUBPASTAS_HTML = frozenset({"material", "orgao", "fornecedor"})
SUBPASTAS_NO_TOPO = SUBPASTAS_HTML | {"dados"}
NO_TOPO = ARQUIVOS_NO_TOPO | SUBPASTAS_NO_TOPO


class SaidaOcupada(RuntimeError):
    """A pasta de saída tem algo que este programa não gerou, ou trocá-la atingiria outra coisa."""


def carga_do_cache() -> exportar.Carga:
    """Os registros das medições 5 e 6, com os totais que a fonte informou para cada consulta."""
    medicao = m16.medicao_sem_rede()
    lotes = [lote for _, lote in m16.ler_lotes(medicao)]
    if medicao.da_rede:
        raise RuntimeError("A leitura usou a rede")
    m05 = json.loads(m16.M05.read_text(encoding="utf-8"))
    m06 = json.loads(m16.M06.read_text(encoding="utf-8"))
    por_pdm = {str(pdm["pdm"]): pdm["registros"] for pdm in m06["pdms"] if pdm["status"] == 200}
    por_pdm.update({str(pdm["pdm"]): pdm["total_de_registros"] for pdm in m05["materiais_variados_por_pdm"] if pdm.get("pdm")})
    por_codigo = {codigo["codigo"]: codigo["total_de_registros"]
                  for codigo in m05["codigos_da_prova"] + m05["codigos_sorteados"]["codigos"]}
    return exportar.Carga(lotes=lotes, coleta_inicio=medicao.primeira, coleta_fim=medicao.ultima,
                          totais_por_pdm=por_pdm, totais_por_codigo=por_codigo)


def entrada(coleta: Path | None = None, sem_cadastro: bool = False, cnpj: Path | None = None, base: Path | None = None,
            pedidos: Retiradas = NENHUMA) -> tuple[exportar.Carga, fornecedores.CadastroDoMes, exportar.Anterior | None]:
    """A carga, o cadastro e a versão anterior de uma geração.

    A carga vem do cache da investigação ou de uma pasta de coleta. O cadastro vem dos intermediários da
    investigação, de uma pasta mensal de `cnpj.py` ou de lugar nenhum, com todos mascarados. A versão anterior é
    a primeira a ser conferida: se ela não serve, ou se faltar algum pedido de retirada,
    nada mais é lido.
    """
    if cnpj and sem_cadastro:
        raise coletar.PedidoInvalido("--cnpj e --sem-cadastro não podem ser usados juntos: um pede o cruzamento, o outro o dispensa")
    anterior = coletar.carregar_base(base) if base else None
    acervo.conferir_retiradas(anterior, pedidos)
    carga = coletar.carregar_carga(coleta, permitir_vazia=bool(base)) if coleta else carga_do_cache()
    if sem_cadastro:
        return carga, fornecedores.SEM_CADASTRO, anterior
    registros = precos.juntar(carga.lotes)["registros"]
    mantidos = acervo.basicos_mantidos(anterior, carga.classes) if anterior else frozenset()
    cadastro = fornecedores.cadastro_do_mes(cnpj, registros, coleta, mantidos, base) if cnpj \
        else fornecedores.cadastro_local(registros, mantidos)
    return carga, cadastro, anterior


def tratar(carga: exportar.Carga, cadastro: fornecedores.CadastroDoMes, anterior: exportar.Anterior | None = None,
           pedidos: Retiradas = NENHUMA) -> exportar.Tratados:
    """A carga tratada, somada às classes mantidas da versão anterior, se houver uma, e com os pedidos de retirada atendidos."""
    acervo.conferir_retiradas(anterior, pedidos)
    mantidos = acervo.basicos_mantidos(anterior, carga.classes) if anterior else frozenset()
    cadastro = cadastro.lendo_junto(mantidos | pedidos.raizes)
    tratados = exportar.tratar(carga, cadastro, pedidos)
    return acervo.acumular(tratados, anterior, cadastro) if anterior else tratados


def medir(tratados: exportar.Tratados, conciliacao: dict, pasta: Path, paginas: int, varridos: int, teto: int) -> dict:
    """Contagens da geração. Nada aqui identifica fornecedor.

    Os fornecedores distintos são os da coleta. Das classes mantidas só dá para contar os que têm nome: quem está
    sem nome não tem identificador na versão anterior e pode ser alguém da coleta nova.
    """
    linhas, publicos, anterior, pedidos = tratados.linhas, tratados.fornecedores.publicos, tratados.anterior, tratados.retiradas
    da_coleta = "" if anterior is None else "_da_coleta"
    atipicos = [linha for linha in linhas if linha["valor_atipico"]]
    conferir = [linha for linha in linhas if linha["unidade_a_conferir"]]
    arquivos = [caminho for caminho in pasta.rglob("*") if caminho.is_file()]
    maior = max(arquivos, key=lambda caminho: (caminho.stat().st_size, caminho.name))
    return {
        "coleta_inicio": tratados.carga.coleta_inicio, "coleta_fim": tratados.carga.coleta_fim,
        "cadastro_do_cnpj": tratados.cadastro,
        "pdms": len({linha["pdm"] for linha in linhas}), "codigos": len({linha["codigo"] for linha in linhas}),
        "classes": len({linha["classe"] for linha in linhas}), "grupos_de_codigo_e_unidade": len(precos.por_grupo(linhas)),
        "registros": len(linhas), "precos_nas_estatisticas": sum(1 for linha in linhas if precos.comparavel(linha)),
        "precos_avaliados_pelas_regras": sum(1 for linha in linhas if linha["valor_atipico"] is not None),
        "valores_atipicos": len(atipicos), "unidade_a_conferir": len(conferir),
        "outro_patamar": sum(1 for linha in linhas if linha["outro_patamar"]),
        "unidade_a_conferir_por_motivo": dict(sorted(Counter(linha["motivo_da_unidade"] for linha in conferir).items())),
        "unidade_a_conferir_e_valor_atipico": sum(1 for linha in conferir if linha["valor_atipico"]),
        "marcas_omitidas": sum(1 for linha in linhas if linha["marca_omitida"]),
        f"fornecedores{da_coleta}": len(publicos),
        f"fornecedores_por_classe{da_coleta}": dict(sorted(Counter(f["classe"] for f in publicos).items())),
        "fornecedores_com_pagina": len({linha["fornecedor_documento"] for linha in linhas} - {None}),
        "registros_por_classe_de_fornecedor": dict(sorted(Counter(linha["fornecedor_classe"] for linha in linhas).items())),
        **({"versao_anterior": {
            "sha256": anterior.sha256, "classes_mantidas": sorted(anterior.origens), "classes_substituidas": sorted(anterior.substituidas),
            "registros_mantidos": len(anterior.linhas), "perderam_o_nome": anterior.perderam_o_nome,
            "fornecedores_com_nome": len({linha["fornecedor_documento"] for linha in anterior.linhas} - {None})}} if anterior else {}),
        **({"retiradas": {
            "pedidos": pedidos.pedidos, "cnpjs_basicos": len(pedidos.raizes), "registros": len(pedidos.registros),
            "registros_fora_do_acervo": len(pedidos.registros.difference(linha["registro"] for linha in linhas))}}
           if pedidos.pedidos else {}),
        **({"ipca": exportar.resumo_do_ipca(linhas, tratados.ipca)} if tratados.ipca else {}),
        **({"anp": exportar.resumo_da_anp(linhas, tratados.anp)} if tratados.anp else {}),
        "conciliacao": {chave: valor for chave, valor in conciliacao.items() if chave != "por_pdm"},
        "pdms_conciliados": sum(1 for linha in conciliacao["por_pdm"] if linha["fechou"]),
        "paginas_html": paginas, "arquivos_varridos": varridos, "por_formato": exportar.tamanho_por_formato(pasta),
        "maior_arquivo": {"arquivo": maior.relative_to(pasta).as_posix(), "bytes": maior.stat().st_size},
        "bytes_do_site": exportar.conferir_tamanho(pasta, teto), "teto_em_bytes": teto}


def nomes_so_da_anterior(linhas: Iterable[dict], anterior: exportar.Anterior) -> dict[str, int]:
    """Quantos fornecedores a versão anterior mostra com nome e esta não mostra mais, e em quantos registros dela.

    Conta também as classes coletadas de novo, que `perderam_o_nome` não olha. Os anexos já publicados não mudam sozinhos: se não
    for zero, a versão anterior continua mostrando esses nomes até alguém cuidar dela.
    """
    ficam = {linha["fornecedor_documento"] for linha in linhas}
    fora = [linha["fornecedor_documento"] for linha in anterior.linhas if linha["fornecedor_documento"] not in ficam | {None}]
    return {"fornecedores": len(set(fora)), "registros": len(fora)}


def _eh_link(caminho: Path) -> bool:
    return caminho.is_symlink() or caminho.is_junction()


def _arquivo_regular(caminho: Path) -> bool:
    return not _eh_link(caminho) and caminho.is_file()


def _pasta_real(caminho: Path) -> bool:
    return not _eh_link(caminho) and caminho.is_dir()


def _caminho_em_dados(valor: object) -> str | None:
    """Caminho relativo sob `dados/` como `exportar.gravar_manifesto` o grava, sem subida nem o próprio manifesto."""
    if not isinstance(valor, str) or "\\" in valor or valor == "dados/manifesto.json":
        return None
    partes = valor.split("/")
    if len(partes) < 2 or partes[0] != "dados" or any(not parte or parte in (".", "..") for parte in partes):
        return None
    return valor


def _manifesto_de_site(caminho: Path) -> frozenset[str] | None:
    """Os caminhos declarados por um manifesto de `exportar.gravar_dados`, ou None. Outros programas gravam arquivo com o mesmo nome."""
    if not _pasta_real(caminho.parent) or not _arquivo_regular(caminho):
        return None
    try:
        manifesto = coletar._ler_objeto(caminho, SaidaOcupada, "O manifesto da saída")
    except SaidaOcupada:
        return None
    arquivos = manifesto.get("arquivos")
    if not (all(acervo._natural(manifesto.get(campo)) for campo in ("versao", "registros"))
            and all(isinstance(manifesto.get(campo), str) for campo in ("fonte", "coleta_inicio", "coleta_fim"))
            and isinstance(arquivos, list) and bool(arquivos)):
        return None
    declarados: set[str] = set()
    for arquivo in arquivos:
        if not isinstance(arquivo, dict):
            return None
        nome = _caminho_em_dados(arquivo.get("arquivo"))
        assinatura = arquivo.get("sha256")
        if nome is None or nome in declarados or not isinstance(assinatura, str) or not re.fullmatch(r"[0-9a-f]{64}", assinatura):
            return None
        declarados.add(nome)
    return frozenset(declarados)


def _dados_de_site(saida: Path) -> bool:
    """`dados/` tem um manifesto de site e exatamente os arquivos que ele declara, sem links nem extras."""
    dados = saida / "dados"
    declarados = _manifesto_de_site(dados / "manifesto.json")
    if declarados is None:
        return False
    esperados = declarados | {"dados/manifesto.json"}
    pastas_esperadas = {"/".join(partes[:indice]) for relativo in declarados
                        for partes in (relativo.split("/"),) for indice in range(2, len(partes))}
    encontrados: set[str] = set()
    pendentes = [dados]
    while pendentes:
        atual = pendentes.pop()
        for entrada in atual.iterdir():
            if _eh_link(entrada):
                return False
            relativo = entrada.relative_to(saida).as_posix()
            if entrada.is_dir():
                if relativo not in pastas_esperadas:
                    return False
                pendentes.append(entrada)
            elif entrada.is_file():
                if relativo not in esperados:
                    return False
                encontrados.add(relativo)
            else:
                return False
    return encontrados == esperados


def _pasta_de_html(pasta: Path) -> bool:
    """Subpasta de páginas do site: só arquivos `.html` regulares, sem links nem subpastas."""
    return _pasta_real(pasta) and all(_arquivo_regular(entrada) and entrada.suffix == ".html" for entrada in pasta.iterdir())


def _pode_substituir(saida: Path) -> bool:
    """A pasta não existe, está vazia ou é uma geração anterior deste programa, sem mais nada ao lado."""
    if _eh_link(saida):
        return False
    if not saida.exists():
        return True
    if not saida.is_dir():
        return False
    entradas = list(saida.iterdir())
    if not entradas:
        return True
    arquivos = ARQUIVOS_NO_TOPO | ARQUIVOS_COM_ENDERECO | {estatico.name for estatico in site.ESTATICOS.iterdir()}
    tem_dados = False
    for entrada in entradas:
        if entrada.name in arquivos:
            if not _arquivo_regular(entrada):
                return False
        elif entrada.name in SUBPASTAS_HTML:
            if not _pasta_de_html(entrada):
                return False
        elif entrada.name == "dados":
            if not _dados_de_site(saida):
                return False
            tem_dados = True
        else:
            return False
    return tem_dados


def _conferir_saida(saida: Path, entradas: Iterable[Path] = ()) -> Path:
    """O caminho real da saída, ou SaidaOcupada se trocar a pasta apagaria ou sujaria algo que não é uma geração anterior."""
    saida = coletar.conferir_destino(saida, SaidaOcupada)
    for lida in (Path(caminho).resolve() for caminho in entradas):
        if lida.is_relative_to(saida) or saida.is_relative_to(lida):
            raise SaidaOcupada(f"{saida} é uma das entradas, contém uma delas ou fica dentro de uma; escolha outra pasta")
    if not _pode_substituir(saida):
        raise SaidaOcupada(f"{saida} tem arquivos que não são de uma geração anterior; escolha outra pasta")
    return saida


def _trocar(nova: Path, saida: Path) -> None:
    """Põe a pasta nova no lugar da anterior. Se a troca falha, a anterior volta."""
    if not saida.exists():
        nova.replace(saida)
        return
    anterior = saida.with_name(f"{saida.name}.anterior-{os.getpid()}")
    saida.replace(anterior)
    try:
        nova.replace(saida)
    except OSError:
        anterior.replace(saida)
        raise
    shutil.rmtree(anterior)


def gerar(carga: exportar.Carga, cadastro: fornecedores.CadastroDoMes, saida: Path, teto: int = exportar.TETO_DO_SITE,
          canal: str | None = None, canal_retirada: str | None = None, anterior: exportar.Anterior | None = None,
          pedidos: Retiradas = NENHUMA, serie: ipca.Serie | None = None, anp: referencias.SerieDaAnp | None = None,
          url_base: str | None = None, entradas: Iterable[Path] = (), responsavel: str | None = None,
          verificacao_google: str | None = None) -> dict:
    """Trata, exporta, monta as páginas, confere e só então troca a pasta de saída. Devolve as medidas.

    `entradas` são os arquivos e pastas de onde vieram os dados: a saída não pode conter nenhum deles nem ficar dentro de um.
    """
    saida = _conferir_saida(saida, entradas)
    canal = site.canal_valido(canal)
    canal_retirada = site.canal_valido(canal_retirada)
    opcionais = {"canal_retirada": canal_retirada, "url_base": novidades.url_base_valida(url_base),
                 "responsavel": site.responsavel_valido(responsavel),
                 "verificacao_google": site.verificacao_valida(verificacao_google)}
    tratados = replace(tratar(carga, cadastro, anterior, pedidos), ipca=serie, anp=anp)
    nova, fichas = (saida.with_name(f"{saida.name}.{papel}-{os.getpid()}") for papel in ("nova", "fichas"))
    nova.mkdir(parents=True)
    try:
        conciliacao = exportar.gravar_dados(tratados, nova, fichas)
        paginas = site.gerar_site(nova, fichas, canal, **{nome: valor for nome, valor in opcionais.items() if valor is not None})
        varridos = exportar.varrer(nova, tratados.fornecedores.guarda)
        medidas = medir(tratados, conciliacao, nova, paginas, varridos, teto)
        if anterior:
            medidas["versao_anterior"]["nomes_so_dela"] = nomes_so_da_anterior(tratados.linhas, anterior)
        _trocar(nova, saida)
    finally:
        shutil.rmtree(nova, ignore_errors=True)
        shutil.rmtree(fichas, ignore_errors=True)
    return medidas


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m observatorio.gerar", description=__doc__.splitlines()[0])
    leitor.add_argument("--saida", type=Path, default=SAIDA, help="pasta do site (padrão: build/fase1)")
    leitor.add_argument("--teto-mb", type=float, default=exportar.TETO_DO_SITE / 1e6, help="tamanho máximo do site, em MB")
    leitor.add_argument("--canal", help="endereço https para reportar erro (ex.: issues do repositório); sem ele, a página avisa que falta")
    leitor.add_argument("--canal-retirada", help="endereço https de formulário privado para pedir retirada de dado")
    leitor.add_argument("--coleta", type=Path, help="pasta de uma coleta terminada; sem ela, o cache das medições 5 e 6")
    leitor.add_argument("--cnpj", type=Path, help="pasta mensal preparada por observatorio.cnpj; sem ela, a da investigação")
    leitor.add_argument("--sem-cadastro", action="store_true", help="não lê o cadastro do CNPJ e mascara todos os fornecedores")
    leitor.add_argument("--base-release", type=Path, help="pasta com os anexos de uma versão anterior; mantém as classes que a coleta não pediu")
    leitor.add_argument("--retiradas", type=Path, help="arquivo local com os pedidos de retirada; fica em dados/ ou fora do repositório")
    leitor.add_argument("--ipca", type=Path, help="série baixada por observatorio.ipca; sem ela, só valores da época")
    leitor.add_argument("--anp", type=Path, help="preços de bomba gravados por observatorio.referencias; sem eles, nenhuma referência aparece")
    leitor.add_argument("--url-base", help="endereço https do site publicado, para o feed, os buscadores e a prévia de link")
    leitor.add_argument("--responsavel", help="quem mantém o site, exibido na seção de contato da metodologia; opcional")
    leitor.add_argument("--verificacao-google", help="código do Google Search Console, só o valor de content; opcional")
    opcoes = leitor.parse_args(argumentos)
    entradas = [caminho for caminho in (opcoes.coleta, opcoes.cnpj, opcoes.base_release, opcoes.retiradas, opcoes.ipca, opcoes.anp)
                if caminho]
    saida = _conferir_saida(opcoes.saida, entradas)  # antes de ler qualquer entrada; `gerar` confere de novo
    try:
        responsavel = site.responsavel_valido(opcoes.responsavel)
        verificacao = site.verificacao_valida(opcoes.verificacao_google)
    except ValueError as erro:
        leitor.error(str(erro))
    try:
        url_base = novidades.url_base_valida(opcoes.url_base)
        serie = ipca.carregar(opcoes.ipca) if opcoes.ipca else None
        anp = referencias.carregar_anp(opcoes.anp) if opcoes.anp else None
        pedidos = retiradas.carregar(opcoes.retiradas) if opcoes.retiradas else NENHUMA
        carga, cadastro, anterior = entrada(opcoes.coleta, opcoes.sem_cadastro, opcoes.cnpj, opcoes.base_release, pedidos)
    except (coletar.PedidoInvalido, retiradas.RetiradasInvalidas, ipca.IpcaInvalido, referencias.ReferenciaInvalida,
            novidades.UrlInvalida) as erro:
        leitor.error(str(erro))
    extra = {nome: valor for nome, valor in (("responsavel", responsavel), ("verificacao_google", verificacao)) if valor is not None}
    medidas = gerar(carga, cadastro, saida, int(opcoes.teto_mb * 1e6), opcoes.canal, opcoes.canal_retirada, anterior, pedidos,
                    serie, anp, url_base, entradas, **extra)
    if medidas.pop("retiradas", {}).get("registros_fora_do_acervo"):  # as contagens não vão para o terminal nem para o arquivo
        print("Aviso: há registro pedido em --retiradas que não está neste acervo. Confira os números no arquivo.", file=sys.stderr)
    texto = json.dumps(medidas, ensure_ascii=False, indent=1)
    saida.with_name(saida.name + "-medidas.json").write_text(texto + "\n", encoding="utf-8", newline="\n")
    print(texto)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
