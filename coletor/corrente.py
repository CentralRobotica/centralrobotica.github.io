# -*- coding: utf-8 -*-
"""
Central Robótica — corrente de coletas no GitHub Actions.

O agendamento ("cron") do GitHub é pouco confiável: em vez de disparar o robô de hora em
hora, chega a disparar só 2 ou 3 vezes por dia (e há dias em que não dispara). Por isso o
robô não depende mais dele: cada rodada, ao terminar, espera cerca de 50 minutos e dispara
a rodada seguinte — uma corrente. O agendamento continua existindo só como vigia, para
religar a corrente se ela parar.

Este script é usado por .github/workflows/atualizar.yml em dois momentos:

  python coletor/corrente.py vigia     no início: esta rodada precisa coletar?
  python coletor/corrente.py proxima   no fim, depois da espera: dispara a próxima rodada

A espera de 50 minutos não é feita aqui: é o "wait timer" do ambiente "espera", configurado
no GitHub em Settings → Environments. Se esse temporizador não existir, este script percebe
(a rodada chega aqui cedo demais) e NÃO dispara nada — assim a corrente nunca vira um laço
de coletas uma atrás da outra.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

WORKFLOW = "atualizar.yml"
RAMO = "main"
ESPERA_MINIMA = 40 * 60  # segundos desde o início da rodada; menos que isso = temporizador ausente
TENTATIVAS = 3          # consultas ao GitHub
TENTATIVAS_DISPARO = 6  # o disparo insiste por uns 10 minutos: é ele que mantém a corrente

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
REPO = os.environ.get("GITHUB_REPOSITORY", "")
MEU_ID = int(os.environ.get("GITHUB_RUN_ID") or 0)
EVENTO = os.environ.get("GITHUB_EVENT_NAME", "")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
ENSAIO = os.environ.get("CORRENTE_ENSAIO") == "1"  # teste: decide tudo, mas não dispara


def api(metodo, caminho, corpo=None):
    dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
    req = urllib.request.Request(f"{API}/repos/{REPO}{caminho}", data=dados, method=metodo)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "corrente-de-coletas")
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    with urllib.request.urlopen(req, timeout=30) as resposta:
        texto = resposta.read().decode("utf-8")
    return json.loads(texto) if texto.strip() else {}


def com_tentativas(funcao, tentativas=TENTATIVAS):
    """Repete a chamada quando o GitHub falha por instantes (espera 5 s, 15 s, 45 s...)."""
    espera = 5
    for n in range(1, tentativas + 1):
        try:
            return funcao()
        except (OSError, ValueError) as erro:  # rede, HTTP 4xx/5xx, resposta ilegível
            if n == tentativas:
                raise
            print(f"  GitHub não respondeu ({erro}); tentativa {n} de {tentativas}, nova em {espera} s.")
            time.sleep(espera)
            espera *= 3


def outras_ativas():
    """Outras rodadas deste robô que ainda não terminaram: coletando, na fila ou na espera."""
    dados = com_tentativas(lambda: api("GET", f"/actions/workflows/{WORKFLOW}/runs?per_page=30"))
    return [r for r in dados.get("workflow_runs", [])
            if r.get("status") != "completed" and r.get("id") != MEU_ID]


def decidir_vigia(evento, meu_id, ativas):
    """Esta rodada precisa coletar? Devolve (sim/não, motivo).

    Só o agendamento pode ser dispensado: ele é o vigia, e só coleta se a corrente parou.
    Corrente viva = existe uma rodada mais antiga ainda coletando ou esperando a hora de
    disparar a seguinte."""
    if evento != "schedule":
        return True, "rodada pedida (corrente, botão ou mudança no robô): coleta sempre."
    antigas = [r for r in ativas if r["id"] < meu_id]
    if antigas:
        return False, (f"a corrente está viva (rodada {antigas[0]['id']} em andamento ou "
                       "na espera): nada a fazer.")
    return True, "nenhuma rodada em andamento: a corrente parou e esta rodada a religa."


def decidir_proxima(meu_id, decorrido, ativas):
    """Esta rodada deve disparar a próxima? Devolve (sim/não, motivo).

    Só existe uma corrente: se outra rodada mais nova já vai coletar (botão, mudança no
    robô), é ela quem dispara a seguinte. Rodadas mais novas do agendamento não contam,
    porque com esta aqui ainda viva elas não coletam."""
    if decorrido < ESPERA_MINIMA:
        return False, (f"esta rodada chegou aqui em {decorrido / 60:.0f} min, sem esperar: o "
                       "ambiente 'espera' está sem o temporizador (Settings → Environments → "
                       "espera → Wait timer = 50). Próxima coleta NÃO disparada.")
    novas = [r for r in ativas if r["id"] > meu_id and r.get("event") != "schedule"]
    if novas:
        return False, f"a rodada {novas[0]['id']}, mais nova, já está em andamento: ela dispara a próxima."
    return True, "disparando a próxima rodada."


def saida(**valores):
    """Entrega valores aos outros jobs do workflow (ou mostra na tela, fora do GitHub)."""
    linhas = "".join(f"{nome}={valor}\n" for nome, valor in valores.items())
    arquivo = os.environ.get("GITHUB_OUTPUT")
    if arquivo:
        with open(arquivo, "a", encoding="utf-8") as f:
            f.write(linhas)
    else:
        print(linhas, end="")


def vigia():
    inicio = int(time.time())
    try:
        ativas = outras_ativas() if EVENTO == "schedule" else []
        coletar, motivo = decidir_vigia(EVENTO, MEU_ID, ativas)
    except Exception as erro:  # na dúvida, coleta: melhor uma coleta a mais do que nenhuma
        coletar, motivo = True, f"não consegui consultar o GitHub ({erro}): coleta por garantia."
    print("Vigia:", motivo)
    saida(coletar="sim" if coletar else "nao", inicio=inicio)
    return 0


def proxima():
    inicio = os.environ.get("INICIO", "").strip()
    if inicio.isdigit():
        decorrido = time.time() - int(inicio)
    else:  # o vigia não deixou a hora de início: pergunta ao GitHub quando a rodada começou
        rodada = com_tentativas(lambda: api("GET", f"/actions/runs/{MEU_ID}"))
        comeco = datetime.fromisoformat(rodada["run_started_at"].replace("Z", "+00:00"))
        decorrido = time.time() - comeco.timestamp()
    try:
        ativas = outras_ativas()
    except Exception as erro:  # sem a lista, dispara assim mesmo: a corrente não pode parar
        print(f"Não consegui listar as rodadas ({erro}); sigo sem essa conferência.")
        ativas = []
    disparar, motivo = decidir_proxima(MEU_ID, decorrido, ativas)
    if not disparar:
        if decorrido < ESPERA_MINIMA:
            print(f"::warning title=Corrente de coletas parada::{motivo}")
        else:
            print("Corrente:", motivo)
        return 0
    if ENSAIO:
        print("Corrente: [ensaio] aqui a próxima rodada seria disparada.")
        return 0
    com_tentativas(lambda: api("POST", f"/actions/workflows/{WORKFLOW}/dispatches", {"ref": RAMO}),
                   TENTATIVAS_DISPARO)
    print("Corrente: próxima rodada disparada.")
    return 0


if __name__ == "__main__":
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    if comando not in ("vigia", "proxima"):
        sys.exit("Uso: python coletor/corrente.py vigia | proxima")
    sys.exit(vigia() if comando == "vigia" else proxima())
