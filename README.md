# Observatório de Compras Públicas

**No ar desde 31/12/2026:** <https://matheuscavalcantef.github.io/observatorio-compras-publicas/>

O site mostra preços de materiais com código de catálogo comprados pelo Compras.gov.br, o
sistema de compras do governo federal, que também atende parte dos estados e municípios. Para
cada item, ele ajuda a responder a duas perguntas: esse preço faz sentido perto do que outros
órgãos pagaram, e quem forneceu.

São 400.388 registros de 141 materiais, em nove classes do catálogo: gasolina, diesel e outros
combustíveis (9130 e 9140), pneus e câmaras de ar (2610), areia, cimento e outros minerais para
construção (5610), produtos de limpeza (7930), papel para higiene (8540), ovos e laticínios (8910),
café, chá e chocolate (8955) e bebidas não alcoólicas (8960). As compras vão de dezembro de 2021 a
dezembro de 2026. Os mesmos dados, em Parquet e com os fornecedores já mascarados, estão nas
[versões do repositório](https://github.com/MatheusCavalcanteF/observatorio-compras-publicas/releases).

O site não cobre as compras feitas em outros sistemas, que são a maior parte das municipais:
essas ficam para fases seguintes, descritas em `docs/plano.md`. Também não cobre serviços, porque
quase nenhum preço de serviço se compara com outro do mesmo código.

## O que existe hoje

- `docs/plano.md`: o que as fontes entregam, a arquitetura, o escopo da primeira versão,
  os riscos e as fases.
- `observatorio/`: núcleo offline da primeira versão — contrato de dados e marcas
  (`precos.py`), cruzamento com o cadastro do CNPJ, mascaramento e lista de quem fornece
  (`fornecedores.py`), exportação em Parquet, JSON e CSV com conciliação, manifesto, varredura
  de dado pessoal e trava de tamanho (`exportar.py`), indicador de qualidade dos dados
  publicados (`qualidade.py`), páginas dos órgãos e comparação com órgãos parecidos
  (`orgaos.py`), páginas dos fornecedores que aparecem com nome (`perfil_fornecedor.py`),
  correção dos preços pelo IPCA (`ipca.py`), classe inferida para item sem código, ainda
  fora do site (`classificar.py`), preços de referência da ANP, que podem entrar nas páginas de combustível, e da
  CMED, ainda fora do site (`referencias.py`), sanções do CEIS e do CNEP, também fora do site
  (`sancoes.py`), contrato e regra de comparação dos preços de serviço, fora do site
  (`servicos.py`), leitores dos preços homologados do TCE-RS (`licitacon.py`) e do Banco de Preços em
  Saúde (`bps.py`), os dois fora do site,
  avisos de novos dados (`novidades.py`), páginas estáticas (`site.py`), geração
  local a partir do cache ou de uma coleta (`gerar.py`), coleta retomável, com os anexos de
  versão do acervo mascarado (`coletar.py`), a junção de uma coleta com as classes de uma versão
  anterior (`acervo.py`), os pedidos de retirada de nome (`retiradas.py`), o cadastro mensal do
  CNPJ, que cruza qualquer coleta com os arquivos da Receita (`cnpj.py`), e as entradas do fluxo de
  publicação (`publicar.py`). Um piloto com a
  classe 2340 rodou contra as fontes reais em 23/12/2026: 1.111 registros de 5 materiais, com a
  conciliação fechada, e 482 fornecedores, dos quais 150 ficam com nome.
- `.github/workflows/ci.yml`: testes sem rede e auditoria das dependências.
- `.github/workflows/publicar.yml`: publicação sob demanda no GitHub Pages e em versões do
  repositório, descrita em "Como publicar". O
  [ensaio completo](https://github.com/MatheusCavalcanteF/observatorio-compras-publicas/actions/runs/51497649223)
  de 24/12/2026, com a mesma classe 2340, baixou os 12 arquivos de Empresas, Simples e Naturezas
  da Receita, leu 28,67 milhões de linhas de sócios em fluxo e terminou em 1h09m44s, com o mesmo
  resultado da rodada local.
- `.github/workflows/mensal.yml` e `observatorio/mensal.py`: rodada mensal com todas as classes no ar, todo dia 18.
  Ver "Rodada mensal".
- `investigacao/`: os scripts que geraram cada número do plano, com semente fixa, e os
  resultados em `investigacao/resultados/`.
- `tests/`: testes sem rede do cliente de coleta, do sorteio, do mascaramento de
  fornecedor (com cada código de natureza jurídica), da validação de CNPJ numérico e
  alfanumérico, do escape de texto, do resumo de preços, da página de prova, da leitura da
  listagem de arquivos do CNPJ, do download desses arquivos, da leitura em fluxo de empresas,
  Simples e sócios, da classificação dos fornecedores da pesquisa de preços, do pacote
  `observatorio/` de ponta a ponta, da coleta e do cadastro aos anexos de versão, do acúmulo de
  classes entre versões, dos pedidos de retirada, do indicador de qualidade, das páginas de fornecedor, dos avisos de novos dados, das páginas dos
  órgãos, da correção pelo IPCA, da classificação de itens sem código, dos preços de referência,
  das sanções, dos preços de serviço, dos
  preços do TCE-RS e do Banco de Preços em Saúde e das regras de segurança dos
  fluxos do GitHub Actions.

## O que a investigação encontrou

Medições de 13 a 28 de novembro de 2026 (cobertura municipal do PNCP atualizada em 29 de dezembro), detalhadas no plano, e decisões até 27 de novembro:

- O Compras.gov.br tinha de 16% a 25% das contratações que o PNCP recebeu em três dias
  sorteados. Das contratações municipais de uma amostra de 1.959, 8% vieram dele. No
  cruzamento municipal dessa amostra (29/12/2026), 700 dos 761 códigos de município
  observados apareceram só nos outros sistemas, 12 nos dois grupos e 0 contratações ficaram
  inconclusivas, mas 0 de 287 materiais municipais sorteados nos outros sistemas tinham
  código de catálogo, unidade e resultado ao mesmo tempo.
- No módulo de contratações do Compras.gov.br, os itens incluídos depois de 17 de abril de
  2026 não trazem código de catálogo. Antes disso, 79% traziam (amostra de 18.477 itens).
- Para o milho verde em conserva comprado por quilograma, a mediana é R$ 16,82 e metade dos
  preços fica entre R$ 13,84 e R$ 20,26, em 1.580 registros com critério de julgamento
  confirmado como preço unitário. Nesse grupo, o menor preço é R$ 0,01 e o maior, R$ 166,67.
- O código do critério de julgamento na pesquisa de preços mistura dois sistemas, e o
  percentual de desconto não basta para separar o maior desconto. Só entra nas estatísticas o
  critério confirmado como preço unitário; um valor desconhecido interrompe a coleta.
- A fonte publica o CPF de fornecedores pessoa física. O projeto mascara pessoa física e
  empresário individual antes de gerar qualquer arquivo publicável. Fornecedor estrangeiro e
  identificador que não é CNPJ nem CPF também saem sem nome, cada um na sua classe.
- Os arquivos abertos do CNPJ, que dizem a natureza jurídica de cada empresa, estão num
  compartilhamento de arquivos da Receita, uma pasta por mês. Para ler a natureza
  jurídica e a opção pelo MEI bastam 1,71 GB dos 7,87 GB publicados em novembro de 2026.
- A tabela de naturezas jurídicas tem sete códigos de uma pessoa só, entre eles o empresário
  individual, e a sociedade limitada de um sócio não tem código próprio. Esses fornecedores
  ficam sem nome, como a pessoa física e o MEI.
  Para achar a limitada de um sócio, o arquivo de sócios é lido em fluxo e só o número e o
  tipo de sócio por CNPJ ficam, sem contar administrador e diretor; nome de sócio nunca é
  guardado.
- Os arquivos de novembro de 2026 foram baixados e conferidos pela forma de cada campo:
  71 milhões de linhas de empresas, 51 milhões do Simples e 29 milhões de sócios, todas no
  leiaute esperado e nenhuma com CNPJ alfanumérico. Dos 3.887 fornecedores de uma amostra de
  resultados, 1.405 (36%) ficam com nome visível; 1.996 são sociedades limitadas de um sócio
  só pessoa física. Basta um sinal de uma pessoa só para mascarar: o cadastro, a natureza
  informada na compra ou a razão social no formato de firma individual. Esses dois últimos
  sinais mascaram 8 fornecedores que o cadastro sozinho exibiria.
- Na pesquisa de preços, que é a fonte da primeira versão, 1.383 dos 5.037 fornecedores de
  15.005 registros ficam com nome visível. O preço continua aparecendo, mas 73% dos registros
  ficam com o fornecedor mascarado, a maioria por ser limitada de um sócio só. A razão social,
  único sinal que essa fonte dá além do cadastro, mascarou sozinha 5 fornecedores. Quando a
  compra traz mais de uma razão social para o mesmo CNPJ, o site mostra a do cadastro.

## Como rodar

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m observatorio.gerar --saida build/fase1
```

Para uma coleta nova, por classe, PDM ou código de item:

```
.venv/Scripts/python -m observatorio.coletar coletar --classe 7510
.venv/Scripts/python -m observatorio.cnpj baixar --mes 2026-11
.venv/Scripts/python -m observatorio.cnpj atualizar-socios --mes 2026-11 --coleta dados/coleta_fase1
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11
.venv/Scripts/python -m observatorio.coletar preparar-release --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11
.venv/Scripts/python -m observatorio.coletar verificar-release build/release
```

Só os três primeiros comandos usam a rede. Os dois primeiros continuam de onde pararam quando
rodam de novo; o terceiro guarda o que leu em disco, mas recomeça a leitura dos arquivos de
sócios. O que eles trazem fica em `dados/`, fora do Git:

- `coletar` guarda cada página aceita da pesquisa de preços;
- `cnpj baixar` traz Empresas, Simples e Naturezas do mês pedido e pula o que já está conferido. O
  arquivo que parou no meio continua do ponto em que estava, se a Receita não o trocou;
- `cnpj atualizar-socios` lê Empresas e Simples em disco e só vai à Receita se faltar o número de
  sócios de algum fornecedor da coleta. Nesse caso, lê os 10 arquivos de sócios em fluxo, sem
  gravar nome nem documento. O resultado fica num índice do mês, que as coletas seguintes
  aproveitam. `cnpj cruzar` faz a parte sem rede e diz quantos fornecedores faltam.

A geração não usa a rede: se um fornecedor da coleta não está no índice, ela para e mostra o
comando a rodar. Se a Receita publica outra versão dos arquivos do mês, o índice é refeito inteiro.
`preparar-release` precisa das mesmas opções de dados e de mascaramento da geração: `--coleta`, `--cnpj` ou
`--sem-cadastro`, `--base-release` e `--retiradas`. As outras, como `--ipca`, `--anp` e `--canal`, são só da
geração. Sem os arquivos do CNPJ, `--sem-cadastro` no lugar de `--cnpj` gera o site com todos os
fornecedores sem nome.

Para somar a coleta às classes de uma versão já publicada, baixe os anexos dela numa pasta e use
`--base-release` com essa pasta, igual nos três comandos:

```
.venv/Scripts/python -m observatorio.cnpj atualizar-socios --mes 2026-11 --coleta dados/coleta_fase1 --base-release build/release-anterior
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --base-release build/release-anterior
.venv/Scripts/python -m observatorio.coletar preparar-release --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --base-release build/release-anterior
```

- A pasta passa por `verificar-release` antes de qualquer leitura. Arquivo a mais, a menos ou
  mudado para tudo.
- A classe pedida com `--classe` substitui a anterior inteira, e as outras são mantidas. Uma classe
  nunca mistura duas coletas: se a coleta traz só parte de uma classe mantida, a geração para e diz
  qual classe coletar.
- Cada classe guarda a data da coleta e o mês do cadastro dela, que as páginas mostram. A
  conciliação e o manifesto dizem o que veio da coleta e o que foi mantido.
- Os anexos não têm nenhum identificador de quem está sem nome. Eles levam só a contagem de
  fornecedores distintos por código e unidade, a mesma que a página mostra, porque ela não pode ser
  refeita depois. Por isso não há total de fornecedores sem nome do acervo inteiro: a mesma pessoa
  pode estar em duas classes.
- Quem tem nome numa classe mantida é conferido de novo com o cadastro da rodada, pelas mesmas
  regras da coleta nova. Uma empresa que virou MEI, ficou com um sócio só ou saiu do cadastro perde
  o nome e o CNPJ em todas as classes e filiais. Por isso o cruzamento também recebe
  `--base-release`: se falta alguém no índice, a geração para e mostra o comando.
- O contrário não acontece: quem estava sem nome continua assim até a classe ser coletada de novo.
- O mês do cadastro da classe mantida passa a ser o da rodada, que é o que responde por quem ainda
  tem nome nela. A razão social mostrada continua a daquela coleta.

A página de metodologia mostra dois endereços, passados à geração. Os dois precisam ser `https://`:

- `--canal`: onde reportar erro nos dados ou no código, como as issues do repositório;
- `--canal-retirada`: formulário privado para pedir a retirada de um dado pessoal. Sem ele, e com
  as issues em `--canal`, a página avisa que é uma versão de trabalho.

`--responsavel`, opcional, diz na mesma página quem mantém o site, numa linha de até 200 caracteres.

A metodologia traz também a seção `metodologia.html#licencas`, listando apenas as fontes oficiais usadas na
geração com link para a ficha de cada conjunto no `dados.gov.br` (conferência de 29/12/2026:
Compras.gov.br e Cadastro do CNPJ sob `Creative Commons Attribution`, IPCA do IBGE sob
`Other (Public Domain)`, e série de combustíveis da ANP sob `Creative Commons Attribution` na ficha
do `dados.gov.br`, mantida desligada por padrão em `incluir_anp=false` por causa do rodapé
`CC BY-ND 3.0` do portal `gov.br`).

As medições estão descritas em `investigacao/README.md`.

### Filial sem razão social

Quando a compra não traz a razão social de uma filial, só aquele CNPJ fica sem nome. As outras
filiais da empresa seguem a regra delas, na coleta nova e nas classes mantidas. A varredura procura o
CNPJ completo da que ficou sem nome. A raiz e a razão social da empresa só são segredo enquanto nenhuma
filial aparece com nome.

### Qualidade dos dados publicados

Cada geração grava `dados/qualidade.json` e a página `qualidade.html`, sem outra coleta: as contas saem
das linhas já mascaradas, inclusive as mantidas de uma versão anterior. O indicador mede o que a fonte
publica, nunca a conduta do órgão, e não tem nota nem ordem por resultado. Ele traz, no geral e por
esfera, UF, classe e unidade compradora com 20 registros ou mais:

- registros com critério confirmado como preço unitário, por maior desconto e não confirmados;
- registros com unidade utilizável, com a marca de unidade a conferir e sem unidade;
- preenchimento de data, UF, município, unidade, capacidade e marca. A marca omitida pelo site conta como
  preenchida, e a capacidade só conta na embalagem que vem com uma medida, porque a fonte põe zero onde
  ela não existe;
- idade dos registros, da data da compra ao fim da coleta.

O atraso de publicação não é medido: a pesquisa de preços não informa quando cada registro foi publicado.

### Filtros de preços

**Filtrar preços** carrega todos os preços comparáveis do material, inclusive os que não cabem no CSV.
O recorte por código e unidade combina região, datas e quantidades com limites inclusivos. Um valor ausente
só exclui a compra se aquele filtro estiver ativo. As medianas usam preços da época. A comparação por UASG
aplica o mesmo recorte aos pares e exclui preços com unidade duvidosa.

O material com mais de 20 combinações de código e unidade tem uma página para cada uma, e a dele detalha só as 20 com mais
registros.

### Órgãos e órgãos parecidos

Cada geração grava também o índice das unidades compradoras (`orgaos.html` e `dados/orgaos.json`) e, para
cada uma com 20 registros ou mais, a página `orgao/<uasg>.html`.
A página traz o que a unidade comprou, a mediana dos preços dela ao lado da de órgãos parecidos, de quem
comprou, a qualidade dos dados publicados e as compras recentes. O código UASG precisa ter seis
algarismos, porque vira nome de arquivo.

- **Órgãos parecidos** são as outras unidades compradoras da mesma esfera e da mesma UF que compraram o
  mesmo código na mesma unidade de fornecimento. São precisos 5 órgãos e 10 preços. Se faltar, valem os
  da mesma esfera no Brasil; se ainda faltar, não há comparação. A página diz qual grupo foi usado.
- **O próprio órgão nunca entra** na mediana dos pares.
- **Quais preços entram:** os das estatísticas em que a unidade não deixa dúvida. A embalagem sem a
  capacidade ou sem a medida já fica fora das estatísticas da página do material. Aqui saem também o
  registro sem unidade e o que tem a marca de unidade a conferir, porque o órgão pode ter um preço só.
- **Dois avisos.** Se o terceiro quartil dos pares passa de 5 vezes o primeiro, eles já não informam a
  mesma coisa, e a razão não é calculada. Se a razão é de 10 vezes ou mais, para cima ou para baixo, ela
  sai com "confira a unidade". As medianas continuam na página nos dois casos.
- **Fornecedores sem nome** aparecem pela classe, com o número de registros. Quantos fornecedores são não
  é informado, porque a classe mantida de uma versão anterior não permite saber.
- As listas seguem o alfabeto. Não há nota nem ordem por preço, e a comparação serve de contexto, não de
  avaliação de quem comprou.

### Fornecedores com nome

Cada geração grava também `fornecedores.html` e `dados/fornecedores.json`, com as pessoas jurídicas que aparecem com nome, e, para
cada uma, a página `fornecedor/<cnpj>.html`: o que foi comprado dela, por quem, em que
estados e as compras recentes, com o link para o registro original. As páginas dos materiais e dos órgãos mostram o fornecedor só pelo
CNPJ, com o link para a página dele.

- **Só tem página a pessoa jurídica confirmada** no cadastro do CNPJ. Pessoa física, empresário individual, MEI e empresa de uma pessoa
  só não têm página, entrada no índice nem arquivo. Quem pediu a retirada também não, e sem o cadastro a lista sai vazia.
- **A lista não é a de todos os fornecedores**, e a página diz isso com números: quantos registros e quantos fornecedores há em cada
  classe sem nome. Se parte dos registros vem de uma versão anterior, o número de fornecedores sai como desconhecido.
- **Dois preços lado a lado:** a mediana do fornecedor e a de todos, no mesmo código e na mesma unidade. A de todos é a da página do
  material e inclui os preços dele. As duas são da época, e com `--ipca` a corrigida vai em letra menor. Sem a unidade
  informada, só a de todos não aparece. Na embalagem sem a capacidade ou sem a medida não aparece nenhuma das duas, porque o preço fica
  fora das contas.
- **Sem ordem de tamanho ou de preço.** As listas seguem o alfabeto. O site não calcula razão, posição, nota nem soma de valores por
  fornecedor.
- **Fora dos buscadores.** A lista `fornecedores.html` e cada `fornecedor/<cnpj>.html` levam `<meta name="robots" content="noindex">`,
  porque a razão social de uma limitada pode ter o sobrenome dos sócios. As outras páginas aparecem normalmente. É um pedido aos
  buscadores, não um bloqueio.

Com o cache da investigação e o cadastro de 2026-11, são 1.383 páginas para 4.012 dos 15.005 registros, com cerca de 10 kB cada uma.
O teto do site inteiro é de 800 MB.

### Avisos de novos dados

Cada geração grava `dados/novidades.json` e `feed.xml`, em Atom 1.0. Qualquer leitor de RSS ou Atom acompanha as cargas novas sem cadastro:
são dois arquivos do site, sem servidor nem serviço de fora. A mesma lista está em `dados.html`, e todas as páginas têm o link.

Cada entrada diz quais classes são novas, quais foram atualizadas, com a diferença de registros e materiais, quais continuam da versão
anterior e quais saíram, porque a fonte não devolveu mais nada delas. Se a geração usou o IPCA ou a ANP, diz também o mês e o período.
**Nada fala de fornecedor**, e um pedido de retirada não vira novidade.

```
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --url-base https://exemplo.org/observatorio
```

- **O histórico viaja nos anexos da versão**, como `novidades.json`, e guarda até 50 publicações. Com `--base-release`, a entrada nova
  entra na frente das anteriores. Uma versão antiga, sem esse anexo, também serve de base: a lista começa na rodada atual. Sem versão
  anterior, ela recomeça.
- **A data é a do fim da coleta**, não a da geração, e o identificador sai dela e do conteúdo. A mesma carga gera os mesmos bytes.
- **`--url-base`** é o endereço público do site, só `https`. Com ele, os links e os identificadores do feed são absolutos, e o site sai
  pronto para os buscadores, como descrito abaixo. Sem ele, os
  links são relativos e os identificadores usam o esquema `tag:`. Nos dois casos o feed é válido, mas trocar o endereço de um
  site já publicado muda os identificadores, e o leitor mostra as entradas de novo.

### Buscadores e prévia de link

Com `--url-base`, a geração acrescenta o que o Google e as redes leem:

- o endereço oficial e a prévia de link de cada página que os buscadores podem ler, com a imagem `cartao.png`;
- o `sitemap.xml`, com essas páginas e a data da coleta de cada uma. As de fornecedor ficam fora do mapa, sem prévia e com `noindex`;
- a `404.html`, que o GitHub Pages mostra num endereço que não existe;
- a descrição do conjunto em `dados.html`, no formato `Dataset` do schema.org, que a busca de dados do Google lê.

A descrição de cada página sai sempre. A de um código e unidade com aviso de dois patamares ou de faixa larga não traz a mediana, porque
quem lê o resultado da busca não vê o aviso.

O GitHub Pages serve o site numa subpasta do domínio, e lá um `robots.txt` não vale. Por isso o mapa precisa ser informado à mão, uma vez,
no [Google Search Console](https://search.google.com/search-console): adicione o site como prefixo do URL, escolha a verificação por tag
HTML e passe só o valor de `content` em `--verificacao-google`, ou na variável `VERIFICACAO_GOOGLE` do fluxo. Depois de publicar, confirme
a verificação e envie `sitemap.xml`.

### Correção pelo IPCA

A série oficial vem do IBGE num pedido só, sem chave, e fica em `dados/`, fora do Git:

```
.venv/Scripts/python -m observatorio.ipca baixar --saida dados/ipca.json
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --ipca dados/ipca.json
```

- A conta usa o número-índice (tabela 1737, variável 2266): preço × índice do último mês ÷ índice do mês
  da compra. O arquivo é conferido a cada leitura: mês faltando, fora de ordem ou com índice que não faz
  sentido para tudo.
- **O preço da compra não muda.** O corrigido aparece ao lado dele nas páginas dos materiais e em duas
  colunas a mais no CSV, vazias no registro que fica fora das estatísticas. O Parquet, a conciliação e os
  anexos de uma versão têm só o da época, e por isso `preparar-release` dispensa `--ipca` e uma versão
  anterior serve de base com qualquer mês.
- **A comparação entre órgãos** usa o preço corrigido dos dois lados. A página e o arquivo dizem para que
  mês, e a mediana da época vai junto.
- **Compra de mês posterior ao último IPCA, ou sem data, fica sem correção.** Nada é estimado: ela conta só
  nos valores da época, fica fora da comparação entre órgãos, e as páginas dizem quantas são.
- Sem `--ipca`, o site sai só com os valores da época.

A [medição 18](investigacao/README.md) conferiu a fonte: 564 meses sem buraco, e a inflação de 2021 a 2024
calculada pela série é a que o IBGE anunciou.

### Itens sem código

`observatorio/classificar.py` sugere a classe de material pela descrição. Primeiro procura um nome do catálogo que abra o
texto e esteja em uma classe só. Onde não acha, compara a descrição com itens que têm código e com os nomes do
catálogo, e só responde com semelhança e distância mínimas para a segunda classe. Nos outros casos deixa sem
classe e diz o motivo. Roda na máquina, sem rede e só com a biblioteca padrão. **Nenhuma página do site usa isso
ainda.**

```
.venv/Scripts/python -m investigacao.m19_classificacao
.venv/Scripts/python -m investigacao.m19_classificacao planilha
.venv/Scripts/python -m investigacao.m19_classificacao avaliar dados/conferencia/outros_sistemas.csv
```

No teste, com 2.659 itens de 126 compras que não entraram no treino ([medição 19](investigacao/README.md)):

- com o texto do catálogo, 99,8% das classes inferidas estavam certas, em 95,6% dos itens;
- sem o nome do material no texto, que imita uma descrição escrita à mão, 95,1%, em 54,6% dos itens.

O acerto em descrição livre de verdade, como a de muitos municípios, ainda não foi medido: quase não há item desses
com código. O segundo comando grava um CSV com 275 deles para conferir à mão, e o terceiro calcula o acerto do
arquivo preenchido. O CSV traz a descrição como foi publicada, então só pode ficar em `dados/` ou fora de um
repositório. Em `classe_conferida` vai o código da classe, `nenhuma` quando nenhuma serve ou `?` quando não dá para
saber.

O que é inferido fica em campos próprios e nunca preenche nem troca o código ou a classe que o órgão informou.

### Preços de referência

`observatorio/referencias.py` lê duas fontes oficiais e compara um preço de compra com elas. A da ANP entra nas páginas de
combustível quando a geração recebe `--anp`. A da CMED está só no módulo: **nenhuma página do site a usa**.

```
.venv/Scripts/python -m observatorio.referencias baixar-anp --pasta dados/referencias --saida dados/anp.json
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --anp dados/anp.json
```

- **ANP, combustíveis.** Preço de bomba por posto, resumido em mediana e quartis por mês, UF e produto. É varejo: não é teto, nem
  preço de atacado, nem de licitação. Serve a quatro códigos do catálogo: gasolina comum, diesel S10, diesel S500 e GLP em
  botijão de 13 kg.
- **CMED, medicamentos.** Limite legal de venda ao governo, por apresentação e alíquota de ICMS. A coluna PMVG da lista só vale
  para quem está sujeito ao CAP; nos outros, o limite é o Preço Fábrica, e o módulo aplica essa regra.

O primeiro comando acha os arquivos pela página da ANP e traz os quatro últimos semestres e os meses que vieram depois deles.
O que já está na pasta não é pedido de novo, e `resumir-anp`, com as mesmas opções, refaz o JSON sem usar a rede. O arquivo tem só os resumos de
grupos com cinco postos ou mais, a origem de cada CSV e um SHA-256 do conteúdo, conferido a cada leitura. Nome, CNPJ,
endereço e bandeira de posto ficam na leitura.

Com `--anp`, cada grupo desses códigos ganha o bloco "Referência de varejo (ANP)", com quantos preços foram comparados, por que os
outros ficaram de fora e a razão entre a compra e a mediana do mesmo mês e UF, a partir de cinco comparações. Os dois lados são
valores da época, com ou sem `--ipca`. O CSV, o Parquet, a conciliação e as outras páginas de material não mudam. Sem `--anp`,
o site sai como antes.

A comparação só sai com a mesma unidade física, uma data dentro da vigência e a mesma UF ou alíquota. Fora disso, ela diz o
motivo. O resultado é uma razão com uma ressalva, sem classificar o preço nem a compra.

Para combustível, as 207 compras do cache que deu para comparar têm razão mediana de 0,996 com a bomba. Para
medicamento ainda não há comparação: o Compras.gov.br não informa qual apresentação foi comprada
([medição 20](investigacao/README.md), que tem os comandos dela). Os arquivos das fontes ficam em `dados/`, fora do Git.

Duas fontes foram avaliadas e ficaram de fora ([medição 22](investigacao/README.md)):

- **SINAPI.** O IBGE publica o custo do metro quadrado de obra por UF, que não se compara com o preço de um saco de cimento. Os preços de
  insumo estão no site da Caixa, que não responde a um programa.
- **FIPE.** A consulta não aceita um pedido de leitura comum, não há licença aberta, e a tabela completa é por contrato.

### Serviços

`observatorio/servicos.py` confere o registro de preço de serviço do Compras.gov.br e diz quais grupos de preços se comparam. **Nenhuma página do
site usa isso, e a medição mostra por quê.**

```
.venv/Scripts/python -m investigacao.m22_servicos_e_referencias baixar
.venv/Scripts/python -m investigacao.m22_servicos_e_referencias medir
```

- Dos 3.114 serviços do catálogo, 86% só aceitam a unidade "UNIDADE", que pode ser uma visita ou o contrato do ano.
- Com quantidade 1, o preço costuma ser o do contrato inteiro. São 40% dos itens de serviço da amostra, contra 7% dos de material.
- Um grupo é comparável quando a unidade mede o serviço, a quantidade é maior que 1, há 20 preços de dez compras, e eles não variam mais que os de
  três quartos dos materiais. Dos 25 códigos lidos, só um passa: aluguel de veículo com motorista, por dia, hora ou quilômetro.
- O módulo não devolve nada do fornecedor nem o texto escrito pelo órgão. Há códigos em que quase todo fornecedor é pessoa física, e o texto às
  vezes traz número no formato de CPF.

### Sanções a fornecedores

`observatorio/sancoes.py` lê os dois cadastros de sanções da CGU, o CEIS e o CNEP, e diz onde a data de cada compra cai em relação
às datas da sanção: `vigente_na_compra`, `anterior_a_compra`, `posterior_a_compra`, `sem_data_fim` ou `sem_data_da_compra`. **Nenhuma
página do site usa isso ainda.**

```
.venv/Scripts/python -m investigacao.m21_sancoes_fornecedores baixar
.venv/Scripts/python -m investigacao.m21_sancoes_fornecedores medir
```

- **Só entra quem já aparece com nome.** Os arquivos trazem CPF e nome de pessoa física sem máscara, e essas linhas somem na leitura.
  O fornecedor sem nome não é procurado, mesmo que o CNPJ dele esteja num dos cadastros.
- **O resultado não diz se a compra podia ser feita.** A abrangência pode não alcançar o órgão que comprou, a sanção pode ter sido
  suspensa pela Justiça e o contrato pode ser anterior. Tipo, abrangência, órgão e datas saem como a fonte escreve.
- **O arquivo é uma fotografia do dia.** Sanção que terminou sai dele. Não achar nada numa compra antiga não quer dizer que não
  havia sanção na época.
- **Sem data final não é o mesmo que vigente.** Quase todo o CNEP está assim, porque multa não tem duração.

No cache, 68 dos 1.383 fornecedores com nome têm algum registro, e 24 dos 4.012 registros de compra deles caem dentro da vigência de uma sanção
([medição 21](investigacao/README.md)). A mesma medição mostra que a fatia do maior fornecedor, calculada só com quem tem nome, engana: a
mediana é 25%, e a de verdade, 9%. Os arquivos e a série ficam em `dados/`, fora do Git.

### Preços de municípios gaúchos

`observatorio/licitacon.py` lê o arquivo de licitações que o TCE-RS publica e devolve o preço unitário de cada item na proposta vencedora, com
quantidade, unidade, data e link para o registro original. **Nenhuma página do site usa isso ainda.**

```
.venv/Scripts/python -m investigacao.m23_tribunais_e_controle baixar
.venv/Scripts/python -m investigacao.m23_tribunais_e_controle medir
```

- O arquivo de 2026 dá 376.390 preços de compras, de 658 órgãos. É a primeira fonte do projeto com preço de compra municipal feita fora do
  Compras.gov.br.
- O item não tem código de catálogo, só um texto livre. Com texto e unidade iguais, os preços variam pouco, mas isso só alcança 0,7% deles. Usar o
  resto depende da correspondência de itens.
- O arquivo traz CPF. O leitor descarta o que tem vencedor sem CNPJ, não devolve documento de ninguém e só aceita o zip em `dados/` ou fora
  de um repositório. A licença não é declarada pelo tribunal.

A [medição 23](investigacao/README.md) também avaliou o TCE-SP, que não publica o preço unitário pago, o TCU, que só entrega as listas de sanção
por POST, e o Querido Diário, que tem o texto dos diários e nenhum dado de compra estruturado.

### Preços de medicamentos e materiais de saúde

`observatorio/bps.py` lê o Banco de Preços em Saúde (BPS), em que estados e municípios registram o que compram, e devolve o preço unitário com o
código do catálogo, a unidade, a data e o registro da Anvisa. **Nenhuma página do site usa isso ainda.**

```
.venv/Scripts/python -m investigacao.m24_bps baixar
.venv/Scripts/python -m investigacao.m24_bps medir
```

- São 437.913 registros de 2020 a 2026, 93% deles municipais, e todos trazem o código de material, o mesmo do Compras.gov.br. O leitor aceita 430.077.
- Os preços do mesmo código e da mesma unidade variam pouco: nos dois últimos anos, 93% dos grupos com preços suficientes passam na regra, contra
  68% nos materiais do Compras.gov.br.
- O registro da Anvisa leva à apresentação exata na lista da CMED, o que o Compras.gov.br não permite.
- A cobertura é pequena e cai: 459 municípios em 2020 e 153 em 2026, até agora.
- A observação das compras judiciais às vezes identifica o paciente. O leitor não lê esse campo e deixa de fora toda compra judicial. Também não
  devolve fornecedor, e só aceita o zip em `dados/` ou fora de um repositório.

Três coisas impedem de pôr isso no site hoje: o arquivo não traz link para o registro original, parte das compras também está no Compras.gov.br, sem
uma chave que diga quais, e a licença do portal é das que não permitem obra derivada. Os números estão na [medição 24](investigacao/README.md).

### Atender um pedido de retirada

Os pedidos ficam num arquivo JSON só na máquina de quem os atende, em `dados/` ou fora do
repositório. **Ele nunca é versionado, publicado nem enviado a lugar nenhum**, e a geração o recusa
em qualquer outra pasta do repositório.

```
{
  "versao": 1,
  "pedidos": [
    {"protocolo": "2026-001", "data": "2026-12-24", "motivo": "controle interno", "cnpjs": ["CNPJ ou raiz"]},
    {"protocolo": "2026-002", "data": "2026-12-26", "registros": [12345678]}
  ]
}
```

- `cnpjs` aceita o CNPJ de 14 posições ou a raiz de 8, sempre como texto. Os dois valem para a
  empresa inteira, com todas as filiais.
- `registros` traz números da coluna `registro` do CSV e do Parquet. Vale só para aquelas linhas: o
  mesmo fornecedor continua com nome nas outras.
- `protocolo`, `data` e `motivo` são opcionais e servem só ao controle de quem atende.

Com o arquivo pronto, some `--retiradas dados/retiradas.json` à geração e a `preparar-release`:

```
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --retiradas dados/retiradas.json
.venv/Scripts/python -m observatorio.coletar preparar-release --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11 --retiradas dados/retiradas.json
```

- O fornecedor perde nome, CNPJ, ressalva e a marca que o identifica, na coleta nova e nas classes
  mantidas. O preço, a quantidade, o órgão e o link da compra continuam, e a conciliação não muda.
- Ele passa a contar como "sem confirmação de pessoa jurídica", junto de quem está nessa classe por
  outro motivo. Uma classe própria mostraria quem fez o pedido. Quem já estava sem nome continua na
  classe em que estava.
- A varredura procura os CNPJs de todas as filiais e as razões sociais do retirado em cada arquivo do
  site e dos anexos, e um achado para a geração. Os pedidos por registro ficam fora dessa busca,
  porque o fornecedor pode aparecer em outras linhas.
- Um arquivo com erro é recusado inteiro. A mensagem diz o número do pedido e o campo, nunca o
  conteúdo. Se um registro pedido não está no acervo, a geração avisa no terminal, sem dizer qual.
- `preparar-release` refaz o tratamento e recusa o site gerado com outros pedidos.

Três cuidados:

1. **Guarde todos os pedidos.** A primeira retirada cria `dados/historico-retiradas.json` na máquina
   da geração. Ele guarda apenas raízes e números de registro. Antes de gerar o site ou preparar a
   versão, todos os pedidos desse histórico precisam estar em `--retiradas`, inclusive sem
   `--base-release`. Os acréscimos são guardados antes da geração. Se ela falhar, repita com a lista
   completa. Não há revogação automática. Mantenha uma cópia privada dos dois arquivos fora das
   pastas de saída e restaure ambos ao mudar de máquina. Uma versão pública só informa se houve
   pedidos e não permite reconstruir a lista. Se faltar o histórico, recupere a cópia privada ou,
   após conferir o arquivo completo com o controle original, refaça o histórico local com
   `python -c "from pathlib import Path; from observatorio import retiradas as r; r.conferir(r.carregar(Path('dados/retiradas.json')))"`.
   Se o arquivo estiver corrompido, preserve-o em separado antes da recuperação.
2. **Apague as versões antigas** em que o nome aparece. O site novo substitui o anterior, mas os
   anexos já publicados continuam no ar até alguém removê-los.
3. **O fluxo do GitHub ainda não recebe esse arquivo.** Ele recusa uma versão anterior feita com
   pedidos, mas não tem como saber deles se `release_anterior` estiver vazia. Depois do primeiro
   pedido atendido, não publique pelo fluxo.

O registro original continua na fonte, com o nome do fornecedor. Só o órgão responsável pode mudá-lo.

## Como publicar

O fluxo `publicar.yml` roda por disparo manual, em Actions > Publicar, ou chamado pela
[rodada mensal](#rodada-mensal). Ele roda os testes,
confere as entradas, coleta as classes pedidas, cruza com o cadastro do CNPJ, gera o site e
verifica os anexos. O que acontece depois depende de duas travas, desligadas por padrão:

- com as duas desligadas é um ensaio: nada é publicado nem guardado, e o resultado fica no log;
- `publicar_site` publica no GitHub Pages, no lugar do site inteiro;
- `publicar_release` cria uma versão com os anexos já mascarados, na tag de `tag_release`. Eles
  são verificados outra vez antes do envio.

`release_anterior` é a tag da versão de onde vêm as classes que a rodada não pede. O fluxo baixa os
anexos dela, confere, cruza com o cadastro quem tem nome neles e soma, como `--base-release`. Uma
versão feita com pedidos de retirada é recusada antes da coleta. Vazia, que é o padrão, o site e a versão saem só
com as classes da rodada. Com ela, cada classe coletada de novo é comparada com a anterior antes da ida à Receita: se alguma
encolheu mais de 5%, a rodada para, porque compra quase nunca some da fonte e a resposta pode ter vindo incompleta. Quem conferiu
que a queda é verdadeira repete com `aceitar_queda`. Para a rodada seguinte poder somar, ligue `publicar_release` sempre que
ligar `publicar_site`: o que não está numa versão não volta.

As outras entradas são `classes` (códigos separados por espaço), `mes_cnpj` (AAAA-MM),
`sem_cadastro` (todos os fornecedores sem nome, sem ir à Receita), `sem_ipca` (só valores da época),
`incluir_anp` (preço de bomba nas páginas de combustível, desligada por padrão), `aceitar_queda` e
`teto_requisicoes`. A série do IPCA é o primeiro pedido da rodada: se ela não vier, a rodada para antes de
coletar, e `sem_ipca` é a saída para publicar assim mesmo. A ANP vem logo depois e segue a mesma regra; a saída é
desligar `incluir_anp`.

Quando uma fonte falha no meio, o passo espera 1 minuto, depois 5, e continua de onde parou, até três vezes ao todo e
dentro do mesmo teto. Isso vale para as quatro fontes: cada execução recebe só o que as anteriores deixaram, e a busca dos
sócios usa o que sobrou do download do cadastro. Bloqueio e resposta fora do formato param na primeira vez. Se a
coleta não cabe no teto, a rodada para, e a seguinte começa do zero: a coleta bruta tem dado
pessoal e não sai do executor, nem como artefato nem como cache.

### Rodada mensal

O fluxo `mensal.yml`, em Actions > Rodada mensal, coleta de novo, inteiras, as classes que estão no ar, todo dia 18.
Ninguém digita nada: `observatorio/mensal.py` lê da versão mais nova quais são as classes e a tag, acha na Receita o último mês do cadastro com todos
os arquivos e monta a tag do dia. Depois, chama o `publicar.yml` com essas entradas, troca o site, cria a versão e apaga a anterior.
Num disparo manual sem marcar `publicar`, é um ensaio: nada é publicado nem apagado.

- **Por que tudo de novo.** A fonte corrige e acrescenta registros de meses passados, e o fornecedor muda de situação no cadastro.
  No ensaio de 01/01/2027, as nove classes pediram 915 requisições, abaixo do teto de 1.500, e a rodada levou 1h50. Com a Receita
  mais lenta, chega perto de 2h20.
- **Classe nova** entra por um disparo manual do Publicar e faz parte das rodadas seguintes sozinha.
- **A versão anterior é apagada** só quando o site e a nova já foram ao ar, a nova, baixada de volta do GitHub, passa na conferência dos
  anexos, foi feita sobre aquela anterior, e nenhuma classe ficou com menos registros, nem um a menos. Se alguma encolheu, a anterior
  fica, e a página da rodada mostra um aviso com a classe e as contagens: apagar passa a ser decisão de quem mantém o projeto, porque
  as rodadas seguintes não voltam a ela. Apagar não tem volta. A tag fica, porque aponta só para o commit.
- **Depois do primeiro pedido de retirada atendido,** a rodada mensal para antes de qualquer pedido às fontes, como o Publicar.

O agendamento é dia 18, às 2h17 em Brasília (`17 5 18 * *`, em UTC). Para desligar, use Actions > Rodada mensal > Disable workflow ou
tire o `schedule` de `mensal.yml`. O dia 18 vem depois do IPCA, que sai por volta do dia 10, e do cadastro do CNPJ, que de agosto a
dezembro de 2026 saiu entre os dias 9 e 16. Em repositório público, o GitHub desliga o agendamento depois de 60 dias sem atividade
no repositório.

O fim do log de `Gerar o site` traz `nomes_so_dela`: quantos fornecedores a versão anterior mostra com nome e a nova não mostra mais.
Se não for zero e a anterior não tiver sido apagada, como num disparo manual do Publicar, os anexos dela continuam com esses nomes até
alguém apagá-los ou trocá-los.

### Configuração

Antes da primeira publicação, em Settings do repositório:

1. em Pages, escolha GitHub Actions como origem;
2. em Secrets and variables > Actions > Variables, crie `CANAL_URL` e `CANAL_RETIRADA_URL`. `URL_BASE`, com o endereço público do
   site, é opcional: sem ele, o site sai sem o que está em "Buscadores e prévia de link". `RESPONSAVEL` e `VERIFICACAO_GOOGLE`, também
   opcionais, são os valores de `--responsavel` e `--verificacao-google`.

Sem os dois endereços, o fluxo recusa publicar o site. `CANAL_RETIRADA_URL` também é recusado se
estiver no GitHub, porque lá o pedido ficaria público. No ensaio, sem `CANAL_URL`, valem as issues
do repositório.

## Licença

O código está sob a [licença MIT](LICENSE). Os dados não entram nela: cada fonte tem a própria licença, e a página de
metodologia do site lista as das fontes usadas em cada geração.
