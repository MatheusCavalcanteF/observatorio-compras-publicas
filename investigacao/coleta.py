"""Cliente HTTP da investigação.

Garante, para todos os scripts de medição:

- só domínios do catálogo (`fontes.json`), sempre por HTTPS;
- teto de requisições por fonte, contado em toda tentativa de rede;
- intervalo mínimo entre chamadas;
- parada na terceira resposta 429 ou 403 seguida da mesma fonte;
- cache local das respostas, fora do Git: rodar de novo não consulta a fonte;
- só métodos de leitura: GET e PROPFIND (listagem de pasta WebDAV).

Uso pela linha de comando, para explorar uma URL já dentro dessas regras:

    python -m investigacao.coleta "https://dadosabertos.compras.gov.br/v3/api-docs"
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CATALOGO = Path(__file__).with_name("fontes.json")
PASTA_CACHE = RAIZ / "dados" / "cache"
USER_AGENT = "observatorio-compras-publicas/0.1 (pesquisa sobre dados abertos de compras publicas)"
TEMPO_LIMITE = 90
STATUS_DE_BLOQUEIO = (429, 403)
# Respostas que dependem só do pedido: vale guardar para não repetir a chamada. 207 é a resposta
# de uma listagem WebDAV (PROPFIND).
STATUS_GUARDADOS = (200, 204, 207, 400, 404, 422)
# Só leitura. PROPFIND lista uma pasta WebDAV, como o compartilhamento de arquivos da Receita.
METODOS_PERMITIDOS = ("GET", "PROPFIND")
# Cabeçalhos que um pedido pode acrescentar. O User-Agent é sempre o do projeto.
CABECALHOS_PERMITIDOS = ("accept", "content-type", "depth")
MAX_TENTATIVAS_ERRO = 3
MAX_REDIRECIONAMENTOS = 3


class ErroDeColeta(Exception):
    """Base dos erros que interrompem a coleta."""


class DominioForaDoCatalogo(ErroDeColeta):
    pass


class TetoAtingido(ErroDeColeta):
    pass


class FonteBloqueada(ErroDeColeta):
    pass


@dataclass
class Resposta:
    url: str
    status: int
    corpo: bytes
    coletado_em: str
    do_cache: bool
    cabecalhos: dict = field(default_factory=dict)
    segundos: float = 0.0

    def json(self):
        return json.loads(self.corpo.decode("utf-8"))

    def texto(self) -> str:
        return self.corpo.decode("utf-8", errors="replace")


class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    """O cliente decide se segue o redirecionamento, depois de conferir o domínio de destino."""

    def redirect_request(self, *args, **kwargs):
        return None


def transporte_urllib(url: str, cabecalhos: dict, tempo_limite: float, metodo: str = "GET",
                      corpo: bytes | None = None):
    """Faz uma requisição. Devolve (status, cabeçalhos, corpo); status 0 indica falha de rede."""
    pedido = urllib.request.Request(url, data=corpo, headers=cabecalhos, method=metodo)
    abridor = urllib.request.build_opener(_SemRedirecionar)
    try:
        with abridor.open(pedido, timeout=tempo_limite) as resposta:
            return resposta.status, dict(resposta.headers.items()), resposta.read()
    except urllib.error.HTTPError as erro:
        return erro.code, dict(erro.headers.items()) if erro.headers else {}, erro.read() or b""
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as erro:
        return 0, {}, f"{type(erro).__name__}: {erro}".encode("utf-8")


def carregar_catalogo(caminho: Path = CATALOGO) -> dict:
    bruto = json.loads(caminho.read_text(encoding="utf-8"))
    fontes = {}
    for fonte in bruto["fontes"]:
        fontes[fonte["dominio"].lower()] = {
            "nome": fonte["nome"],
            "teto": int(fonte.get("teto", bruto["teto_padrao"])),
        }
    return {
        "intervalo": float(bruto["intervalo_segundos"]),
        "bloqueios": int(bruto["bloqueios_seguidos_para_parar"]),
        "fontes": fontes,
    }


def montar_url(base: str, parametros: dict | None = None) -> str:
    """URL com os parâmetros em ordem fixa, para que o mesmo pedido tenha sempre a mesma chave de cache."""
    if not parametros:
        return base
    pares = sorted((str(k), str(v)) for k, v in parametros.items() if v is not None)
    separador = "&" if "?" in base else "?"
    return base + separador + urllib.parse.urlencode(pares)


class Coletor:
    def __init__(self, catalogo: dict | None = None, pasta_cache: Path = PASTA_CACHE,
                 transporte=transporte_urllib, dormir=time.sleep, relogio=time.monotonic):
        self.catalogo = catalogo or carregar_catalogo()
        self.pasta = Path(pasta_cache)
        self.transporte = transporte
        self.dormir = dormir
        self.relogio = relogio
        self._ultima_chamada = None

    # ---------- catálogo, orçamento e cache ----------

    def dominio_de(self, url: str) -> str:
        partes = urllib.parse.urlsplit(url)
        dominio = (partes.hostname or "").lower()
        if partes.scheme != "https":
            raise DominioForaDoCatalogo(f"Só HTTPS é aceito: {url}")
        if partes.username or partes.password or dominio not in self.catalogo["fontes"]:
            raise DominioForaDoCatalogo(f"Domínio fora do catálogo de fontes: {dominio or url}")
        return dominio

    # O teto de cada fonte fica em um arquivo próprio. Assim, dois scripts podem rodar ao mesmo
    # tempo em fontes diferentes sem um apagar a contagem do outro. Na mesma fonte, um por vez.
    def _caminho_da_conta(self, dominio: str) -> Path:
        return self.pasta / "_orcamento" / f"{dominio}.json"

    def _conta(self, dominio: str) -> dict:
        caminho = self._caminho_da_conta(dominio)
        if caminho.is_file():
            return json.loads(caminho.read_text(encoding="utf-8"))
        return {"requisicoes": 0, "bloqueios_seguidos": 0, "parada": False, "status": {}}

    def _gravar_conta(self, dominio: str, conta: dict) -> None:
        caminho = self._caminho_da_conta(dominio)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        provisorio = caminho.with_suffix(".tmp")
        provisorio.write_text(json.dumps(conta, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        provisorio.replace(caminho)

    def orcamento(self) -> dict:
        """Uso do teto por fonte, só das fontes já chamadas."""
        pasta = self.pasta / "_orcamento"
        if not pasta.is_dir():
            return {}
        return {caminho.stem: json.loads(caminho.read_text(encoding="utf-8")) for caminho in sorted(pasta.glob("*.json"))}

    @staticmethod
    def _pedido(metodo: str, cabecalhos: dict | None, corpo: bytes | None):
        """Confere método e cabeçalhos e devolve o pedido na forma usada pela chave de cache."""
        metodo = metodo.upper()
        if metodo not in METODOS_PERMITIDOS:
            raise ErroDeColeta(f"Método fora da lista de leitura: {metodo}")
        extras = {str(k).lower(): str(v) for k, v in (cabecalhos or {}).items()}
        recusados = sorted(set(extras) - set(CABECALHOS_PERMITIDOS))
        if recusados:
            raise ErroDeColeta(f"Cabeçalho não permitido: {', '.join(recusados)}")
        return metodo, dict(sorted(extras.items())), corpo or b""

    def _caminhos_cache(self, dominio: str, url: str, pedido=("GET", {}, b"")):
        # GET simples mantém a chave antiga (só a URL), para o cache da Etapa 0 continuar valendo.
        if pedido == ("GET", {}, b""):
            semente = url.encode("utf-8")
        else:
            metodo, extras, corpo = pedido
            semente = json.dumps([metodo, url, extras, hashlib.sha256(corpo).hexdigest()]).encode("utf-8")
        chave = hashlib.sha256(semente).hexdigest()
        pasta = self.pasta / dominio
        return pasta / f"{chave}.meta.json", pasta / f"{chave}.corpo"

    def no_cache(self, url: str, saltos: int = 0, pedido=("GET", {}, b"")) -> Resposta | None:
        meta, corpo = self._caminhos_cache(self.dominio_de(url), url, pedido)
        if not (meta.is_file() and corpo.is_file()):
            return None
        dados = json.loads(meta.read_text(encoding="utf-8"))
        if dados.get("redireciona_para"):
            if saltos >= MAX_REDIRECIONAMENTOS or dados["redireciona_para"] == url:
                return None
            return self.no_cache(dados["redireciona_para"], saltos + 1, pedido)
        return Resposta(url=url, status=dados["status"], corpo=corpo.read_bytes(), coletado_em=dados["coletado_em"],
                        do_cache=True, cabecalhos=dados.get("cabecalhos", {}), segundos=dados.get("segundos", 0.0))

    def _guardar(self, dominio: str, url: str, resposta: Resposta, redireciona_para: str | None = None,
                 pedido=("GET", {}, b"")) -> None:
        meta, corpo = self._caminhos_cache(dominio, url, pedido)
        meta.parent.mkdir(parents=True, exist_ok=True)
        corpo.write_bytes(resposta.corpo)
        meta.write_text(json.dumps({
            "url": url, "metodo": pedido[0], "status": resposta.status, "coletado_em": resposta.coletado_em,
            "cabecalhos": resposta.cabecalhos, "segundos": resposta.segundos,
            "redireciona_para": redireciona_para,
        }, ensure_ascii=False, indent=1), encoding="utf-8")

    def _registrar(self, linha: dict) -> None:
        self.pasta.mkdir(parents=True, exist_ok=True)
        with (self.pasta / "_registro.jsonl").open("a", encoding="utf-8") as saida:
            saida.write(json.dumps(linha, ensure_ascii=False) + "\n")

    # ---------- rede ----------

    def _uma_tentativa(self, dominio: str, url: str, pedido=("GET", {}, b"")) -> Resposta:
        """Uma chamada de rede: confere o teto, espera o intervalo, conta e registra."""
        conta = self._conta(dominio)
        teto = self.catalogo["fontes"][dominio]["teto"]
        if conta["parada"]:
            raise FonteBloqueada(f"{dominio}: coleta parada após {self.catalogo['bloqueios']} respostas 429/403 seguidas")
        if conta["requisicoes"] >= teto:
            raise TetoAtingido(f"{dominio}: teto de {teto} requisições atingido")

        if self._ultima_chamada is not None:
            falta = self.catalogo["intervalo"] - (self.relogio() - self._ultima_chamada)
            if falta > 0:
                self.dormir(falta)
        # A chamada é contada antes de sair: se o script for interrompido no meio, ela já está no teto.
        conta["requisicoes"] += 1
        self._gravar_conta(dominio, conta)
        inicio = self.relogio()
        metodo, extras, corpo_pedido = pedido
        enviados = {"Accept": "*/*", **{k.title(): v for k, v in extras.items()}, "User-Agent": USER_AGENT}
        status, cabecalhos, corpo = self.transporte(url, enviados, TEMPO_LIMITE, metodo=metodo,
                                                    corpo=corpo_pedido or None)
        self._ultima_chamada = self.relogio()
        segundos = round(self._ultima_chamada - inicio, 2)
        agora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        conta["status"][str(status)] = conta["status"].get(str(status), 0) + 1
        conta["bloqueios_seguidos"] = conta["bloqueios_seguidos"] + 1 if status in STATUS_DE_BLOQUEIO else 0
        if conta["bloqueios_seguidos"] >= self.catalogo["bloqueios"]:
            conta["parada"] = True
        self._gravar_conta(dominio, conta)
        guardados = {k: v for k, v in cabecalhos.items()
                     if k.lower() in ("content-type", "location", "retry-after", "last-modified", "content-length")
                     or k.lower().startswith(("x-rate", "ratelimit"))}
        self._registrar({"quando": agora, "dominio": dominio, "url": url, "metodo": metodo, "status": status,
                         "bytes": len(corpo), "segundos": segundos, "cabecalhos": guardados})
        if conta["parada"]:
            raise FonteBloqueada(f"{dominio}: {self.catalogo['bloqueios']} respostas 429/403 seguidas; coleta parada")
        return Resposta(url=url, status=status, corpo=corpo, coletado_em=agora, do_cache=False,
                        cabecalhos=guardados, segundos=segundos)

    def obter(self, base: str, parametros: dict | None = None, usar_cache: bool = True, metodo: str = "GET",
              cabecalhos: dict | None = None, corpo: bytes | None = None) -> Resposta:
        """Pedido de leitura com cache. Erros de rede e 5xx têm novas tentativas; 429 e 403 também, até a parada.

        `metodo`, `cabecalhos` e `corpo` servem ao PROPFIND; um GET simples não precisa deles.
        """
        pedido = self._pedido(metodo, cabecalhos, corpo)
        url = montar_url(base, parametros)
        visitados = set()
        for _ in range(MAX_REDIRECIONAMENTOS + 1):
            visitados.add(url)
            dominio = self.dominio_de(url)
            if usar_cache:
                guardada = self.no_cache(url, pedido=pedido)
                if guardada is not None:
                    return guardada
            resposta = None
            for tentativa in range(1, MAX_TENTATIVAS_ERRO + 1):
                resposta = self._uma_tentativa(dominio, url, pedido)
                repetir = resposta.status in STATUS_DE_BLOQUEIO or resposta.status == 0 or resposta.status >= 500
                if not repetir or tentativa == MAX_TENTATIVAS_ERRO:
                    break
                self.dormir(15 * tentativa if resposta.status in STATUS_DE_BLOQUEIO else 3 * tentativa)
            if resposta.status in (301, 302, 303, 307, 308) and resposta.cabecalhos:
                destino = next((v for k, v in resposta.cabecalhos.items() if k.lower() == "location"), None)
                if destino:
                    destino = urllib.parse.urljoin(url, destino)
                    self.dominio_de(destino)  # recusa destino fora do catálogo antes de seguir
                    if destino in visitados:
                        # Redirecionamento em círculo (comum em páginas que exigem cookie): devolve como veio.
                        return resposta
                    self._guardar(dominio, url, resposta, redireciona_para=destino, pedido=pedido)
                    url = destino
                    continue
            if resposta.status in STATUS_GUARDADOS:
                self._guardar(dominio, url, resposta, pedido=pedido)
            return resposta
        raise ErroDeColeta(f"Redirecionamentos demais: {url}")


def main(argumentos=None) -> int:
    argumentos = list(sys.argv[1:] if argumentos is None else argumentos)
    coletor = Coletor()
    if not argumentos or argumentos[0] == "--orcamento":
        usado = coletor.orcamento()
        for dominio, fonte in coletor.catalogo["fontes"].items():
            conta = usado.get(dominio)
            if conta:
                print(f"{dominio}: {conta['requisicoes']}/{fonte['teto']} {conta['status']}"
                      + (" PARADA" if conta["parada"] else ""))
        return 0
    resposta = coletor.obter(argumentos[0])
    origem = "cache" if resposta.do_cache else "rede"
    print(f"# {resposta.status} {origem} {len(resposta.corpo)} bytes {resposta.segundos}s {resposta.coletado_em}",
          file=sys.stderr)
    limite = int(argumentos[1]) if len(argumentos) > 1 else 3000
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(resposta.texto()[:limite])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
