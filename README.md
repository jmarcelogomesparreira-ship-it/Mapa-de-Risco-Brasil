# ⚠️ Mapa de Risco Brasil

**Acidentes de trabalho no Brasil por estado, cidade, setor (CNAE) e profissão (CBO), com dados oficiais e abertos.**

🔗 **Acesse:** https://jmarcelogomesparreira-ship-it.github.io/mapa-de-risco-brasil/

Feito para dois públicos:

- **Quem quer entender o problema:** a aba *A história* conta, em linguagem de reportagem, quantos trabalhadores se acidentam e morrem, em quais setores e em que parte do corpo.
- **Técnicos e profissionais de SST:** a *Ferramenta* abre a ficha de qualquer um dos 5.570 municípios ou de qualquer atividade (CNAE), com profissões mais atingidas, partes do corpo, agentes causadores, **NRs ligadas à atividade** e exportação em CSV.

<!-- PRINTS: adicionados após a primeira coleta de dados reais -->

## O que tem dentro

| Aba | O que mostra |
|---|---|
| **A história** | "A cada X horas um trabalhador morre", tendência ano a ano, setores líderes, boneco do corpo atingido, idade e tipo de acidente |
| **Mapa 3D** | Estados "levantam" conforme o risco (acidentes, por 100 mil hab. ou óbitos). Clique num estado para ver o mapa das cidades |
| **Ferramenta** | Busca por cidade ou setor, ficha completa, comparação entre cidades, NRs sugeridas, exportar CSV |
| **Rankings** | Setores mais letais (óbitos a cada mil acidentes), cidades com maior taxa, profissões |
| **Modo TV** | Telas girando a cada 12 s, no estilo de sala de controle, para deixar na TV do SESMT |

## Fontes

- **CAT — Comunicação de Acidente de Trabalho** — INSS/Dataprev, [Portal de Dados Abertos](https://dadosabertos.dataprev.gov.br/dataset/inss-comunicacao-de-acidente-de-trabalho-cat)
- **IBGE** — população estimada por município (SIDRA 6579) e [API de Malhas v3](https://servicodados.ibge.gov.br/api/docs/malhas?versao=3), consultada ao vivo pelo mapa (com cópia local de reserva)

## Como funciona

```
atualizar.bat (no PC, uma vez por mês)
   └─ scripts/coletar.py
        ├─ descobre os arquivos da CAT pela API CKAN do portal de dados abertos do INSS (Dataprev de reserva)
        ├─ lê milhões de linhas e resume por ano, UF, município, CNAE, CBO, parte do corpo
        ├─ baixa população e malhas do IBGE
        └─ grava JSONs leves em data/
index.html (GitHub Pages) lê data/*.json + API de Malhas do IBGE
```

Por que no PC e não no GitHub Actions? Os portais do INSS e da Dataprev recusam conexões de servidores fora do Brasil, e os robôs do GitHub rodam nos EUA. A coleta roda num computador no Brasil e envia só os JSONs resumidos.

**Para atualizar:** clone o repositório, tenha Python e Git instalados e dê dois cliques em `atualizar.bat`.

Tecnologias: Python (pandas), HTML/JS puro, Three.js (3D), Chart.js, GitHub Pages.

## Limitações (importante)

- Só cobre **emprego com carteira assinada** (CAT do INSS). Informais, MEIs e servidores de regime próprio ficam de fora.
- Existe **subnotificação**: o número real de acidentes é maior.
- O município é o **do empregador**, não necessariamente onde o acidente aconteceu.
- A taxa usa **população total** (não número de trabalhadores) como base. É uma aproximação.
- As NRs sugeridas são referência por atividade e **não substituem o PGR** da empresa.

## Autor

**Marcelo José Gomes Parreira** — técnico em Segurança do Trabalho e analista de dados, Iturama/MG.
[LinkedIn](https://www.linkedin.com/in/marcelo-jos%C3%A9-gomes-parreira-101b352ab) · [Portfólio](https://jmarcelogomesparreira-ship-it.github.io)
