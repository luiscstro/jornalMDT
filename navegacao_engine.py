"""
navegacao_engine.py
--------------------
Regras da navegação do Novo Mundo com Log Pose 3A. Lógica pura (sem Discord
e sem planilha): recebe o estado do bando + a lista de ilhas e devolve o
novo estado. Fica fácil de testar e de ajustar as constantes abaixo.

Resumo das regras (ver docs/REGRAS_NAVEGACAO.md):
- Bando parte de Raijin, Risky Red ou Mystoria. Depois de explorar, o Log
  Pose sincroniza 3 ilhas, cada agulha com um tipo (Estável/Moderada/Instável).
- Áreas 1 -> 2 -> 3 -> Laugh Tale, liberadas por Dressrosa, Wano e Elbaph
  (só sincronizam depois de 20 progressões na área).
- Totto Land (Área 2): se uma agulha sorteia, as 3 apontam pra lá.
"""

import copy
import datetime
import random

from navegacao_dados import NOME_TOTTO, NOME_LAUGH_TALE

# --- Constantes de balanceamento (ajuste aqui) ---------------------------------
PROGRESSOES_PRINCIPAL = 20      # progressões na área pra ilha principal poder sincronizar
PROGRESSOES_SAIR_TOTTO = 5      # progressões dentro de Totto Land pra poder sair
DIAS_RESSINCRONIZAR_TOTTO = 7   # espera pra ressincronizar quando Totto é apontada
PESO_AREA_ANTERIOR = 0.1        # chance relativa de ilhas de áreas já exploradas (área atual = 1)
PESO_PRINCIPAL = 5              # chance relativa da ilha principal quando liberada
CHANCE_SECRETA = 0.10           # na falha: chance de achar uma Ilha Secreta (Novo Mundo)
CHANCE_CALM = 0.50              # na falha de agulha Instável: chance de achar uma ilha do Calm Belt
PROG_SECRETA = 2.0              # progressão ao explorar uma Ilha Secreta
PROG_CALM = 3.0                 # progressão ao explorar uma ilha do Calm Belt

AGULHAS = {
    "E": {"rotulo": "Estável", "emoji": "🟢", "cd": 0, "prog": 1.0},
    "M": {"rotulo": "Moderada", "emoji": "🟡", "cd": 2, "prog": 1.5},
    "I": {"rotulo": "Instável", "emoji": "🔴", "cd": 5, "prog": 3.0},
}


class ErroRegra(Exception):
    """Violação de regra, com mensagem pronta pra mostrar ao usuário."""


def _agora():
    return datetime.datetime.now(datetime.timezone.utc)


def _chave(nome: str) -> str:
    return (nome or "").strip().lower()


def _nomes(lista) -> set:
    return {_chave(n) for n in lista}


# ---------------------------------------------------------------------------
# Estado
# ---------------------------------------------------------------------------

def novo_estado(bando: str, ilha_inicial: str) -> dict:
    return {
        "bando": bando,
        "area": 1,
        "local": ilha_inicial,
        "prog_area": 0.0,
        "no_totto": False,
        "prog_totto": 0.0,
        "totto_apontado": False,
        "totto_ressinc_em": None,
        "totto_saiu": False,
        "agulhas": [],
        "sync_id": 0,
        "visitadas": [ilha_inicial],
        "secretas": [],
        "calm": [],
        "fim": False,
    }


def _principal_da_area(ilhas: list, area: int):
    return next((i for i in ilhas if i["area"] == area and i["tipo"] == "principal"), None)


def _limite_principal(area: int) -> int:
    return 0 if area >= 4 else PROGRESSOES_PRINCIPAL


# ---------------------------------------------------------------------------
# Sincronização do Log Pose
# ---------------------------------------------------------------------------

def _sortear_sem_repeticao(candidatos: list, qtd: int, rng) -> list:
    """candidatos: [(ilha, peso)]. Sorteio ponderado sem reposição."""
    restantes = list(candidatos)
    escolhidos = []
    while restantes and len(escolhidos) < qtd:
        item = rng.choices(restantes, weights=[p for _, p in restantes], k=1)[0]
        escolhidos.append(item[0])
        restantes.remove(item)
    return escolhidos


def _pool_normal(estado: dict, ilhas: list) -> list:
    """[(ilha, peso)] de tudo que o Log Pose pode apontar fora de Totto Land."""
    visitadas = _nomes(estado["visitadas"])
    area = estado["area"]
    pool = []
    for i in ilhas:
        if i["tipo"] == "sincronizavel" and isinstance(i["area"], int) and i["area"] <= area:
            if _chave(i["nome"]) in visitadas:
                continue
            pool.append((i, 1 if i["area"] == area else PESO_AREA_ANTERIOR))
        elif i["tipo"] == "totto" and area >= 2:
            # Totto nunca sai do pool: dá pra voltar lá quantas vezes quiser.
            pool.append((i, 1 if area == 2 else PESO_AREA_ANTERIOR))

    principal = _principal_da_area(ilhas, area)
    if (principal and _chave(principal["nome"]) not in visitadas
            and estado["prog_area"] >= _limite_principal(area)):
        pool.append((principal, PESO_PRINCIPAL))
    return pool


def _tipos_agulhas(rng) -> list:
    """Sempre uma Estável, uma Moderada e uma Instável, em ordem aleatória."""
    tipos = ["E", "M", "I"]
    rng.shuffle(tipos)
    return tipos


def _agulha(ilha: dict, tipo: str) -> dict:
    return {
        "ilha": ilha["nome"], "tipo": tipo, "area": ilha["area"],
        "principal": ilha["tipo"] == "principal", "totto": ilha["tipo"] == "totto",
    }


def sincronizar(estado: dict, ilhas: list, rng=random, agora=None, forcar: bool = False) -> dict:
    """Sincroniza o Log Pose. Devolve o NOVO estado (o original não é alterado).
    Levanta ErroRegra se não for possível."""
    agora = agora or _agora()
    e = copy.deepcopy(estado)
    e["sync_id"] = estado.get("sync_id", 0) + 1  # invalida botões de sincronizações antigas

    if e["fim"]:
        raise ErroRegra("Esse bando já chegou em **Laugh Tale**. A jornada acabou! 🏴‍☠️")

    if e["totto_apontado"] and e["totto_ressinc_em"] and not forcar:
        liberado = datetime.datetime.fromisoformat(e["totto_ressinc_em"])
        if agora < liberado:
            raise ErroRegra(
                f"As agulhas estão apontando pra **Totto Land**. O bando pode ir pra lá (botões da mensagem do `/navegar`) "
                f"ou esperar pra ressincronizar: <t:{int(liberado.timestamp())}:R>."
            )

    e["totto_apontado"] = False
    e["totto_ressinc_em"] = None

    # --- Dentro de Totto Land: só ilhas do arquipélago, tudo Estável ---
    if e["no_totto"]:
        visitadas = _nomes(e["visitadas"])
        candidatos = [(i, 1) for i in ilhas if i["tipo"] == "totto_ilha" and _chave(i["nome"]) not in visitadas]
        if not candidatos:
            raise ErroRegra(
                "Não há ilhas de Totto Land disponíveis pra sincronizar (cadastre na aba **NM_Ilhas** "
                "com tipo `totto_ilha`, ou todas já foram visitadas). Se tiver "
                f"{PROGRESSOES_SAIR_TOTTO} progressões, use o painel `/navegacao` pra sair de Totto Land."
            )
        escolhidas = _sortear_sem_repeticao(candidatos, 3, rng)
        e["agulhas"] = [_agulha(i, "E") for i in escolhidas]
        return e

    pool = _pool_normal(e, ilhas)
    if not pool:
        raise ErroRegra("Não há nenhuma ilha disponível pra sincronizar. Confira a aba **NM_Ilhas**.")

    # Em Laugh Tale: a ilha final sempre aparece numa das agulhas.
    if e["area"] >= 4:
        final = next((par for par in pool if par[0]["nome"] == NOME_LAUGH_TALE), None)
        if final:
            resto = [p for p in pool if p is not final]
            escolhidas = [final[0]] + _sortear_sem_repeticao(resto, 2, rng)
            rng.shuffle(escolhidas)
        else:
            escolhidas = _sortear_sem_repeticao(pool, 3, rng)
    else:
        escolhidas = _sortear_sem_repeticao(pool, 3, rng)

    # Totto Land sorteada (e o bando ainda nunca saiu de lá): todas as agulhas apontam pra ela.
    totto = next((i for i in escolhidas if i["tipo"] == "totto"), None)
    if totto and not e["totto_saiu"]:
        e["agulhas"] = [_agulha(totto, "E") for _ in range(3)]
        e["totto_apontado"] = True
        e["totto_ressinc_em"] = (agora + datetime.timedelta(days=DIAS_RESSINCRONIZAR_TOTTO)).isoformat()
        return e

    e["agulhas"] = [_agulha(i, t) for i, t in zip(escolhidas, _tipos_agulhas(rng))]
    return e


# ---------------------------------------------------------------------------
# Viajar (resultado do Teste de Navegação)
# ---------------------------------------------------------------------------

def viajar(estado: dict, ilhas: list, agulha: int, sucesso: bool, rng=random) -> tuple:
    """Aplica o resultado do Teste de Navegação pra agulha escolhida (1 a 3).
    Retorna (novo_estado, resultado) com resultado = {"tipo": ..., "ilha": ..., "prog": ...}."""
    e = copy.deepcopy(estado)
    if e["fim"]:
        raise ErroRegra("Esse bando já chegou em **Laugh Tale**.")
    if not e["agulhas"]:
        raise ErroRegra("O Log Pose não está sincronizado. Use `/navegar` primeiro.")
    if not 1 <= agulha <= len(e["agulhas"]):
        raise ErroRegra(f"Escolha uma agulha de 1 a {len(e['agulhas'])}.")

    ag = e["agulhas"][agulha - 1]
    e["agulhas"] = []
    e["totto_apontado"] = False
    e["totto_ressinc_em"] = None

    # ---------------- sucesso ----------------
    if sucesso:
        if ag["totto"]:
            e["no_totto"] = True
            e["prog_totto"] = 0.0
            e["local"] = ag["ilha"]
            return e, {"tipo": "totto_entrada", "ilha": ag["ilha"], "prog": 0.0}

        if ag["principal"]:
            e["visitadas"].append(ag["ilha"])
            e["local"] = ag["ilha"]
            e["prog_area"] = 0.0
            if ag["ilha"] == NOME_LAUGH_TALE:
                e["fim"] = True
                return e, {"tipo": "laugh_tale", "ilha": ag["ilha"], "prog": 0.0}
            e["area"] += 1
            return e, {"tipo": "principal", "ilha": ag["ilha"], "prog": 0.0, "area": e["area"]}

        prog = 1.0 if e["no_totto"] else AGULHAS[ag["tipo"]]["prog"]
        e["prog_area"] += prog
        if e["no_totto"]:
            e["prog_totto"] += prog
        e["visitadas"].append(ag["ilha"])
        e["local"] = ag["ilha"]
        return e, {"tipo": "chegada", "ilha": ag["ilha"], "prog": prog}

    # ---------------- falha ----------------
    if e["no_totto"]:
        # Dentro de Totto Land não existem Ilhas Secretas: rola-se um Desastre (/encontromaritimo).
        return e, {"tipo": "falha_totto", "ilha": None, "prog": 0.0}

    if ag["tipo"] == "I":
        if rng.random() >= CHANCE_CALM:
            return e, {"tipo": "falha_nada", "ilha": None, "prog": 0.0, "calm": True}
        achadas = _nomes(e["calm"])
        candidatas = [i for i in ilhas if i["tipo"] == "calm" and _chave(i["nome"]) not in achadas]
        if not candidatas:
            return e, {"tipo": "calm_vazio", "ilha": None, "prog": 0.0}
        ilha = rng.choice(candidatas)
        e["calm"].append(ilha["nome"])
        e["local"] = ilha["nome"]
        e["prog_area"] += PROG_CALM
        return e, {"tipo": "calm", "ilha": ilha["nome"], "prog": PROG_CALM, "nivel": ilha.get("nota", "")}

    if rng.random() >= CHANCE_SECRETA:
        return e, {"tipo": "falha_nada", "ilha": None, "prog": 0.0, "calm": False}
    achadas = _nomes(e["secretas"])
    candidatas = [i for i in ilhas if i["tipo"] == "secreta" and i["area"] == e["area"]
                  and _chave(i["nome"]) not in achadas]
    if not candidatas:
        return e, {"tipo": "secreta_vazia", "ilha": None, "prog": 0.0}
    ilha = rng.choice(candidatas)
    e["secretas"].append(ilha["nome"])
    e["local"] = ilha["nome"]
    e["prog_area"] += PROG_SECRETA
    return e, {"tipo": "secreta", "ilha": ilha["nome"], "prog": PROG_SECRETA}


# ---------------------------------------------------------------------------
# Sair de Totto Land
# ---------------------------------------------------------------------------

def sair_totto(estado: dict) -> dict:
    e = copy.deepcopy(estado)
    if not e["no_totto"]:
        raise ErroRegra("Esse bando não está em Totto Land.")
    if e["prog_totto"] < PROGRESSOES_SAIR_TOTTO:
        raise ErroRegra(
            f"Só dá pra sair de Totto Land com **{PROGRESSOES_SAIR_TOTTO} progressões** dentro do arquipélago "
            f"(o bando tem **{formatar_prog(e['prog_totto'])}**)."
        )
    e["no_totto"] = False
    e["totto_saiu"] = True
    e["agulhas"] = []
    return e


def formatar_prog(valor: float) -> str:
    return str(int(valor)) if float(valor).is_integer() else f"{valor:.1f}"


# ---------------------------------------------------------------------------
# Ilhas visitadas (pro painel)
# ---------------------------------------------------------------------------

def _lista_da_ilha(ilha: dict) -> str:
    """Em qual lista do estado a ilha é registrada."""
    return {"secreta": "secretas", "calm": "calm"}.get(ilha["tipo"], "visitadas")


def marcar_visitada(estado: dict, ilhas: list, nome: str):
    """Marca uma ilha cadastrada como visitada (correção manual da staff).
    Não mexe em área, progressão nem local. Devolve (novo_estado, ilha)."""
    ilha = next((i for i in ilhas if _chave(i["nome"]) == _chave(nome)), None)
    if ilha is None:
        raise ErroRegra(f"Não achei a ilha **{nome.strip()}** no cadastro. Confira o nome em `/navegacao` > 🏝️ Ilhas.")
    if ilha["tipo"] == "totto":
        raise ErroRegra("Totto Land não entra em ilhas visitadas: ela é controlada pelo ✏️ Ajustar (Está em Totto Land?).")
    e = copy.deepcopy(estado)
    lista = _lista_da_ilha(ilha)
    if _chave(ilha["nome"]) in _nomes(e[lista]):
        raise ErroRegra(f"**{ilha['nome']}** já está nas ilhas visitadas desse bando.")
    e[lista].append(ilha["nome"])
    if any(_chave(a.get("ilha")) == _chave(ilha["nome"]) for a in e["agulhas"]):
        e["agulhas"] = []  # o Log Pose atual apontava pra ela: invalida
        e["totto_apontado"] = False
        e["totto_ressinc_em"] = None
        e["sync_id"] = e.get("sync_id", 0) + 1
    return e, ilha


def desmarcar_visitada(estado: dict, nome: str):
    """Tira uma ilha das visitadas (ela volta a poder ser sorteada). Devolve (novo_estado, nome_registrado)."""
    e = copy.deepcopy(estado)
    for lista in ("visitadas", "secretas", "calm"):
        for registrada in e[lista]:
            if _chave(registrada) == _chave(nome):
                e[lista].remove(registrada)
                return e, registrada
    raise ErroRegra(f"**{nome.strip()}** não está nas ilhas visitadas desse bando.")


def resumo_visitadas(estado: dict, ilhas: list) -> list:
    """[(rótulo, [nomes na ordem da viagem], total_na_categoria)] — só categorias com algo
    visitado ou com total > 0. Ilhas que não existem mais no banco vão em "Outras"."""
    por_nome = {_chave(i["nome"]): i for i in ilhas}
    comuns = ("inicial", "sincronizavel", "principal")
    grupos = {}
    outras = []
    for nome in estado["visitadas"]:
        ilha = por_nome.get(_chave(nome))
        if ilha is None:
            outras.append(nome)
        elif ilha["tipo"] == "totto_ilha":
            grupos.setdefault("Totto Land", []).append(nome)
        elif isinstance(ilha["area"], int):
            grupos.setdefault(f"Área {ilha['area']}", []).append(nome)
        else:
            outras.append(nome)

    resultado = []
    for area in (1, 2, 3, 4):
        total = sum(1 for i in ilhas if i["area"] == area and i["tipo"] in comuns)
        rotulo = f"Área {area}"
        if grupos.get(rotulo) or total:
            resultado.append((rotulo, grupos.get(rotulo, []), total))
    total_totto = sum(1 for i in ilhas if i["tipo"] == "totto_ilha")
    if grupos.get("Totto Land") or total_totto:
        resultado.append(("Totto Land", grupos.get("Totto Land", []), total_totto))
    resultado.append(("Ilhas Secretas", list(estado["secretas"]), sum(1 for i in ilhas if i["tipo"] == "secreta")))
    resultado.append(("Calm Belt", list(estado["calm"]), sum(1 for i in ilhas if i["tipo"] == "calm")))
    if outras:
        resultado.append(("Outras", outras, len(outras)))
    return resultado
