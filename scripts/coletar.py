"""
Mapa de Risco Brasil — coletor de dados da CAT.

Lê os arquivos mensais da CAT (INSS, Plano de Dados Abertos, D.SDA.PDA.005.CAT.AAAAMM.ZIP)
e gera JSONs leves em data/ para o site.

Uso:
  python scripts/coletar.py PASTA_COM_OS_ZIPS      (arquivos já baixados)
  python scripts/coletar.py                        (baixa do portal do INSS; só funciona no Brasil)

Regras importantes (descobertas olhando os dados reais):
  * Cada arquivo é o mês de EMISSÃO da CAT (AAAAMM do nome). Alguns arquivos vêm "acumulados"
    (ex.: 202506 traz também jul e ago). Para não contar duas vezes, cada linha só vale no
    arquivo cujo mês é igual ao mês da "Data Emissão CAT".
  * Há meses em que o INSS publicou muito menos CATs que o normal (falha de publicação).
    Mês com menos de 50% da mediana é marcado como incompleto e fica fora das contas.
  * Textos vêm cortados em 20 caracteres; nomes de CNAE completos vêm do IBGE (data/ibge/cnae.json).
"""
import glob
import hashlib
import io
import json
import os
import re
import sys
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict
from statistics import median

import pandas as pd
import requests

DATA = "data"
UF_COD = {"11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO",
          "21": "MA", "22": "PI", "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL", "28": "SE", "29": "BA",
          "31": "MG", "32": "ES", "33": "RJ", "35": "SP", "41": "PR", "42": "SC", "43": "RS",
          "50": "MS", "51": "MT", "52": "GO", "53": "DF"}
UFNOME = {"RO": "Rondônia", "AC": "Acre", "AM": "Amazonas", "RR": "Roraima", "PA": "Pará", "AP": "Amapá",
          "TO": "Tocantins", "MA": "Maranhão", "PI": "Piauí", "CE": "Ceará", "RN": "Rio Grande do Norte",
          "PB": "Paraíba", "PE": "Pernambuco", "AL": "Alagoas", "SE": "Sergipe", "BA": "Bahia",
          "MG": "Minas Gerais", "ES": "Espírito Santo", "RJ": "Rio de Janeiro", "SP": "São Paulo",
          "PR": "Paraná", "SC": "Santa Catarina", "RS": "Rio Grande do Sul", "MS": "Mato Grosso do Sul",
          "MT": "Mato Grosso", "GO": "Goiás", "DF": "Distrito Federal"}
PORTAL = "https://dadosabertos.inss.gov.br/api/3/action/package_show"
SLUGS = ["comunicacoes-de-acidente-de-trabalho-cat-plano-de-dados-abertos-jun-2023-a-dez-2027"]


def norm(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def limpa(v):
    v = str(v or "").strip()
    n = v.lower()
    if not v or n == "nan" or "class" in n or n in ("ignorado", "nao informado", "não informado", "em branco", "zerado"):
        return None
    return v


# ---------------- entrada ----------------
def arquivos_locais(pasta):
    fs = [f for f in glob.glob(os.path.join(pasta, "*")) if f.lower().endswith(".zip") or f.lower().endswith(".csv")]
    return [{"nome": os.path.basename(f), "abre": (lambda f=f: open(f, "rb").read())} for f in fs]


def arquivos_portal():
    S = requests.Session()
    out = []
    for slug in SLUGS:
        r = S.get(f"{PORTAL}?id={slug}", timeout=(20, 120))
        r.raise_for_status()
        for x in r.json()["result"]["resources"]:
            u = x.get("url") or ""
            if u.lower().endswith((".zip", ".csv")):
                out.append({"nome": u.rsplit("/", 1)[-1], "abre": (lambda u=u: S.get(u, timeout=(20, 900)).content)})
    return out


def ref_do_nome(nome):
    m = re.search(r"(20\d{2})(0[1-9]|1[0-2])", nome)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def ler(raw):
    if raw[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(raw))
        n = [x for x in z.namelist() if x.lower().endswith(".csv")][0]
        raw = z.read(n)
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        txt = raw.decode("latin-1")
    df = pd.read_csv(io.StringIO(txt), sep=";", header=None, dtype=str, skiprows=1, on_bad_lines="skip", engine="python")
    cab = [norm(c) for c in txt.split("\n", 1)[0].split(";")]
    return df, cab


def colunas(cab):
    def i(*k, n=1):
        achou = [j for j, c in enumerate(cab) if all(x in c for x in k)]
        return achou[n - 1] if len(achou) >= n else None
    return {"data": i("data", "acidente"), "cbo": i("cbo"), "cbo_d": i("cbo", n=2), "cnae": i("cnae"),
            "cnae_d": i("cnae", n=2), "obito": i("obito"), "munic": i("munic", "empr"), "lesao": i("natureza"),
            "parte": i("parte", "corpo"), "agente": i("agente"), "tipo": i("tipo do acidente"), "sexo": i("sexo"),
            "nasc": i("nascimento"), "emissao": i("emissao")}


def mes_de(serie):
    m = serie.astype(str).str.extract(r"(\d{2})/(\d{2})/(\d{4})")
    return (m[2] + "-" + m[1]).where(m[2].notna())


def filtra(df, c, ref):
    """Mantém só as linhas emitidas no mês do arquivo (evita duplicar arquivos acumulados)."""
    if c["emissao"] is not None and ref:
        em = mes_de(df[c["emissao"]])
        ok = (em == ref)
        if ok.mean() > 0.3:   # se a coluna existe de verdade
            return df[ok]
    return df


# ---------------- agregação ----------------
class Agg:
    def __init__(self):
        self.mes = Counter(); self.mes_ob = Counter()
        self.uf = defaultdict(Counter); self.uf_ob = defaultdict(Counter); self.uf_cnae = defaultdict(Counter)
        self.mun = defaultdict(Counter); self.mun_ob = defaultdict(Counter); self.mun_nome = {}
        self.mun_cnae = defaultdict(Counter); self.mun_cbo = defaultdict(Counter); self.mun_parte = defaultdict(Counter)
        # detalhe para o Painel BI
        self.mun_mes = defaultdict(Counter); self.mun_mes_ob = defaultdict(Counter); self.mun_cnae_ob = defaultdict(Counter)
        self.mun_cbo_ob = defaultdict(Counter); self.mun_tipo = defaultdict(Counter); self.mun_sexo = defaultdict(Counter)
        self.mun_idade = defaultdict(Counter); self.mun_lesao = defaultdict(Counter); self.mun_agente = defaultdict(Counter)
        self.cnae = defaultdict(Counter); self.cnae_ob = defaultdict(Counter); self.cnae_desc = {}
        self.cnae_uf = defaultdict(Counter); self.cnae_parte = defaultdict(Counter)
        self.cnae_agente = defaultdict(Counter); self.cnae_mun = defaultdict(Counter)
        self.cbo = Counter(); self.cbo_ob = Counter(); self.cbo_desc = {}
        self.parte = defaultdict(Counter); self.lesao = defaultdict(Counter); self.agente = defaultdict(Counter)
        self.tipo = defaultdict(Counter); self.sexo = defaultdict(Counter); self.idade = defaultdict(Counter)
        self.linhas = 0

    def add(self, df, c, ref):
        a = ref[:4]
        col = lambda k: df[c[k]].tolist() if c.get(k) is not None and c[k] in df else [None] * len(df)
        D = {k: col(k) for k in ("cbo", "cbo_d", "cnae", "cnae_d", "obito", "munic", "lesao", "parte", "agente", "tipo", "sexo", "nasc")}
        for i in range(len(df)):
            self.linhas += 1
            ob = 1 if norm(D["obito"][i]).startswith("s") else 0
            self.mes[ref] += 1; self.mes_ob[ref] += ob
            mc = re.match(r"\s*(\d{6})-?(.*)", str(D["munic"][i] or ""))
            uf = None
            if mc and mc.group(1) != "000000":
                mcod = mc.group(1); uf = UF_COD.get(mcod[:2])
                if not uf:
                    mcod = None
                elif mcod not in self.mun_nome:
                    self.mun_nome[mcod] = mc.group(2).strip()
            else:
                mcod = None
            cc = re.sub(r"\D", "", str(D["cnae"][i] or ""))[:4]
            cc = cc.zfill(4) if cc and cc != "0000" else None
            if cc and cc not in self.cnae_desc and limpa(D["cnae_d"][i]):
                self.cnae_desc[cc] = limpa(D["cnae_d"][i])
            bc = re.sub(r"\D", "", str(D["cbo"][i] or ""))[:6]
            bc = bc if bc and bc != "000000" else None
            if bc and bc not in self.cbo_desc:
                d = limpa(re.sub(r"^\d+-", "", str(D["cbo_d"][i] or "")))
                if d: self.cbo_desc[bc] = d
            p, l, ag, t, sx = (limpa(D[k][i]) for k in ("parte", "lesao", "agente", "tipo", "sexo"))
            if uf:
                self.uf[uf][a] += 1; self.uf_ob[uf][a] += ob
                if cc: self.uf_cnae[uf][cc] += 1
            if mcod:
                self.mun[mcod][a] += 1; self.mun_ob[mcod][a] += ob
                self.mun_mes[mcod][ref] += 1; self.mun_mes_ob[mcod][ref] += ob
                if cc: self.mun_cnae[mcod][cc] += 1; self.mun_cnae_ob[mcod][cc] += ob
                if bc: self.mun_cbo[mcod][bc] += 1; self.mun_cbo_ob[mcod][bc] += ob
                if p: self.mun_parte[mcod][p] += 1
                if t: self.mun_tipo[mcod][t] += 1
                if sx: self.mun_sexo[mcod][sx] += 1
                if l: self.mun_lesao[mcod][l] += 1
                if ag: self.mun_agente[mcod][ag] += 1
            if cc:
                self.cnae[cc][a] += 1; self.cnae_ob[cc][a] += ob
                if uf: self.cnae_uf[cc][uf] += 1
                if p: self.cnae_parte[cc][p] += 1
                if ag: self.cnae_agente[cc][ag] += 1
                if mcod: self.cnae_mun[cc][mcod] += 1
            if bc: self.cbo[bc] += 1; self.cbo_ob[bc] += ob
            if p: self.parte[a][p] += 1
            if l: self.lesao[a][l] += 1
            if ag: self.agente[a][ag] += 1
            if t: self.tipo[a][t] += 1
            if sx: self.sexo[a][sx] += 1
            nm = re.search(r"(19\d{2}|20\d{2})$", str(D["nasc"][i] or "").strip())
            if nm:
                idade = int(a) - int(nm.group(1))
                if 14 <= idade <= 80:
                    faixa = "14-17" if idade < 18 else "18-24" if idade < 25 else "25-34" if idade < 35 else \
                        "35-44" if idade < 45 else "45-54" if idade < 55 else "55-64" if idade < 65 else "65+"
                    self.idade[a][faixa] += 1
                    if mcod: self.mun_idade[mcod][faixa] += 1


def top(counter, n):
    return [[k, v] for k, v in counter.most_common(n)]


def carregar(nome, padrao):
    try:
        return json.load(open(f"{DATA}/ibge/{nome}", encoding="utf-8"))
    except Exception:
        return padrao


def salvar(nome, obj):
    with open(f"{DATA}/{nome}", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def main():
    os.makedirs(f"{DATA}/municipios", exist_ok=True)
    fontes = arquivos_locais(sys.argv[1]) if len(sys.argv) > 1 else arquivos_portal()
    fontes.sort(key=lambda x: (ref_do_nome(x["nome"]) or "", x["nome"]))
    print(f"{len(fontes)} arquivos", flush=True)

    # passo 1: ler, tirar repetidos, contar por mês de emissão
    lidos, hashes, contagem, meta = [], set(), Counter(), {"arquivos": [], "ignorados": []}
    for x in fontes:
        ref = ref_do_nome(x["nome"])
        raw = x["abre"]()
        h = hashlib.md5(raw).hexdigest()
        if h in hashes or not ref:
            meta["ignorados"].append(x["nome"]); continue
        hashes.add(h)
        df, cab = ler(raw)
        c = colunas(cab)
        antes = len(df)
        df = filtra(df, c, ref)
        contagem[ref] += len(df)
        lidos.append((ref, df, c))
        meta["arquivos"].append({"nome": x["nome"], "ref": ref, "linhas": antes, "usadas": len(df)})
        print(f"  {ref}: {len(df):>7} de {antes:>7} linhas", flush=True)

    med = median(contagem.values())
    validos = {m for m, n in contagem.items() if n >= 0.5 * med}
    meses = {m: [contagem[m], m in validos] for m in sorted(contagem)}
    meses_validos = Counter(m[:4] for m in validos)
    print("mediana mensal", med, "| meses válidos", len(validos), "de", len(contagem), flush=True)

    # passo 2: agregar só os meses completos
    A = Agg()
    for ref, df, c in lidos:
        if ref in validos:
            A.add(df, c, ref)
    del lidos

    popj = carregar("populacao.json", {"ano": None, "pop": {}})
    pop, nomes, cnae_ibge = popj.get("pop", {}), carregar("municipios.json", {}), carregar("cnae.json", {})
    desc_cnae = lambda c: cnae_ibge.get(c) or A.cnae_desc.get(c, "")
    try:
        cbo_ref = json.load(open(f"{DATA}/ref/cbo.json", encoding="utf-8"))
    except Exception:
        cbo_ref = {}
    A.cbo_desc = {**A.cbo_desc, **cbo_ref}
    anos = sorted(meses_validos)
    pop_uf = Counter()
    for cod, p in pop.items():
        u = UF_COD.get(cod[:2])
        if u: pop_uf[u] += p

    resumo = {
        "atualizado": time.strftime("%Y-%m-%d"),
        "fonte": "CAT — INSS (Plano de Dados Abertos); população, municípios, CNAE e malhas — IBGE",
        "anos": [int(a) for a in anos], "meses_validos": {a: meses_validos[a] for a in anos},
        "meses": {m: [v[0], A.mes_ob.get(m, 0), v[1]] for m, v in meses.items()},
        "mediana_mensal": med, "pop_ano": popj.get("ano"), "linhas_lidas": A.linhas,
        "brasil": {a: [sum(A.mes[m] for m in A.mes if m[:4] == a), sum(A.mes_ob[m] for m in A.mes_ob if m[:4] == a)] for a in anos},
        "uf": {u: {"nome": UFNOME[u], "pop": pop_uf.get(u), "anos": {a: [A.uf[u][a], A.uf_ob[u][a]] for a in anos if A.uf[u][a]},
                   "cnae": top(A.uf_cnae[u], 8)} for u in UFNOME},
        "cnae": [{"cod": c, "desc": desc_cnae(c), "acid": sum(A.cnae[c].values()), "obitos": sum(A.cnae_ob[c].values()),
                  "anos": {a: [A.cnae[c][a], A.cnae_ob[c][a]] for a in anos if A.cnae[c][a]}}
                 for c in sorted(A.cnae, key=lambda k: -sum(A.cnae[k].values()))],
        "cbo": [{"cod": c, "desc": A.cbo_desc.get(c, ""), "acid": n, "obitos": A.cbo_ob[c]} for c, n in A.cbo.most_common(150)],
        "parte": {a: top(A.parte[a], 40) for a in anos}, "lesao": {a: top(A.lesao[a], 15) for a in anos},
        "agente": {a: top(A.agente[a], 15) for a in anos}, "tipo": {a: top(A.tipo[a], 6) for a in anos},
        "sexo": {a: top(A.sexo[a], 4) for a in anos}, "idade": {a: dict(A.idade[a]) for a in anos},
    }
    salvar("resumo.json", resumo)

    det = {}
    for item in resumo["cnae"][:500]:
        c = item["cod"]
        det[c] = {"uf": dict(A.cnae_uf[c]), "parte": top(A.cnae_parte[c], 8), "agente": top(A.cnae_agente[c], 8),
                  "mun": [[m, n, nomes.get(m) or A.mun_nome.get(m, "")] for m, n in A.cnae_mun[c].most_common(15)]}
    salvar("cnae_detalhe.json", det)

    por_uf = defaultdict(dict)
    for mc in set(A.mun) | set(pop):
        uf = UF_COD.get(mc[:2])
        if not uf: continue
        tot = sum(A.mun[mc].values())
        por_uf[uf][mc] = {"n": nomes.get(mc) or A.mun_nome.get(mc, mc), "pop": pop.get(mc),
                          "a": {a: [A.mun[mc][a], A.mun_ob[mc][a]] for a in anos if A.mun[mc][a]}, "t": tot,
                          "cnae": top(A.mun_cnae[mc], 8) if tot else [],
                          "cbo": [[c, n, A.cbo_desc.get(c, "")] for c, n in A.mun_cbo[mc].most_common(6)] if tot else [],
                          "parte": top(A.mun_parte[mc], 6) if tot else []}
    for uf, d in por_uf.items():
        salvar(f"municipios/{uf}.json", d)

    # Painel BI: detalhe completo por cidade (só cidades com acidentes)
    os.makedirs(f"{DATA}/bi", exist_ok=True)
    bi = defaultdict(dict)
    for mc in A.mun:
        uf = UF_COD.get(mc[:2])
        if not uf: continue
        bi[uf][mc] = {
            "m": {m: [A.mun_mes[mc][m], A.mun_mes_ob[mc][m]] for m in sorted(A.mun_mes[mc])},
            "cnae": [[c, n, A.mun_cnae_ob[mc][c]] for c, n in A.mun_cnae[mc].most_common(25)],
            "cbo": [[c, n, A.mun_cbo_ob[mc][c], A.cbo_desc.get(c, "")] for c, n in A.mun_cbo[mc].most_common(15)],
            "parte": top(A.mun_parte[mc], 20), "lesao": top(A.mun_lesao[mc], 10), "agente": top(A.mun_agente[mc], 10),
            "tipo": dict(A.mun_tipo[mc]), "sexo": dict(A.mun_sexo[mc]), "idade": dict(A.mun_idade[mc]),
        }
    for uf, d in bi.items():
        salvar(f"bi/{uf}.json", d)
    # referência de UF e Brasil para comparação no painel (proporções do período todo)
    def soma_dict(dd):
        c = Counter()
        for v in dd.values(): c.update(v)
        return c
    ref_uf = {}
    for uf in UFNOME:
        ms = [m for m in A.mun if UF_COD.get(m[:2]) == uf]
        ref_uf[uf] = {"tipo": dict(sum((A.mun_tipo[m] for m in ms), Counter())), "sexo": dict(sum((A.mun_sexo[m] for m in ms), Counter())),
                      "ob": sum(sum(A.mun_ob[m].values()) for m in ms), "acid": sum(sum(A.mun[m].values()) for m in ms)}
    salvar("bi/_ref.json", {"uf": ref_uf, "brasil": {"tipo": dict(soma_dict(A.tipo)), "sexo": dict(soma_dict(A.sexo)),
                                                      "ob": sum(A.mes_ob.values()), "acid": sum(A.mes.values())}})
    salvar("busca.json", [[mc, v["n"], uf, v["t"]] for uf, d in por_uf.items() for mc, v in d.items()])
    meta.update({"meses": meses, "pop_municipios": len(pop), "nomes_cnae_ibge": len(cnae_ibge)})
    salvar("meta.json", meta)
    print("ok:", A.linhas, "linhas agregadas; anos", anos, dict(meses_validos), flush=True)


if __name__ == "__main__":
    main()
