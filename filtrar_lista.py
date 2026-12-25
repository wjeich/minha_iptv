#https://raw.githubusercontent.com/diokleycf/iptv-lista/refs/heads/main/LISTA_COMPLETA.m3u

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import re
import time
import unicodedata
import requests

URL_LISTA = "https://raw.githubusercontent.com/diokleycf/iptv-lista/refs/heads/main/LISTA_COMPLETA.m3u"
PASTA_ATUAL = Path(__file__).resolve().parent
ARQUIVO_FILTRO = PASTA_ATUAL / "lista_de_canais.txt"
ARQUIVO_SAIDA = PASTA_ATUAL / "lista_validos.m3u"

HEADERS = {
    "User-Agent": "VLC/3.0.18 LibVLC/3.0.18",
    "Accept": "*/*",
}
TIMEOUT = 15
MAX_WORKERS = 2
PAUSA_RETENTATIVA = 2.0


def normalizar(texto: str) -> str:
    """Remove acentos e deixa em minúsculas para comparação exata."""
    nfkd = unicodedata.normalize("NFKD", texto)
    sem_acento = "".join(c for c in nfkd if not unicodedata.combining(c))
    return sem_acento.lower().strip()


def carregar_filtro_txt(caminho: Path) -> dict[str, int]:
    """Lê os nomes exatos do lista_de_canais.txt e guarda a posição (ordem) de cada um."""
    if not caminho.exists():
        caminho.write_text(
            "GLOBO\nSBT\nRecord\nBand\nSporTV\nCNN Brasil\n",
            encoding="utf-8",
        )
        print(f"Arquivo {caminho.name} criado com exemplos. Edite-o e rode novamente.")
        return {}

    ordem_desejada = {}
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        limpa = normalizar(linha)
        if limpa and not limpa.startswith("#"):
            if limpa not in ordem_desejada:
                ordem_desejada[limpa] = len(ordem_desejada)
    return ordem_desejada


def baixar_lista(url: str) -> list[str]:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text.splitlines()


def extrair_nome_canal(extinf: str) -> str:
    """Extrai o nome visível do canal após a última vírgula do #EXTINF."""
    if "," in extinf:
        return extinf.rsplit(",", 1)[1].strip()
    return extinf


def remover_grupo_extinf(extinf: str) -> str:
    """Remove o atributo group-title="..." da linha #EXTINF."""
    sem_grupo = re.sub(r'\s*group-title="[^"]*"', "", extinf, flags=re.IGNORECASE)
    return re.sub(r"\s+,", ",", sem_grupo).strip()


def extrair_e_filtrar(
    linhas: list[str], ordem_desejada: dict[str, int]
) -> list[tuple[int, str, str, str]]:
    """Extrai canais exatos, remove grupos e anota a posição definida no TXT."""
    canais = []
    urls_vistas = set()
    extinf_atual = None

    for linha in linhas:
        linha = linha.strip()
        if not linha:
            continue
        if linha.startswith("#EXTINF"):
            extinf_atual = linha
        elif not linha.startswith("#"):
            if linha.endswith("/error.txt") or not extinf_atual:
                extinf_atual = None
                continue
            nome_canal = normalizar(extrair_nome_canal(extinf_atual))
            if nome_canal in ordem_desejada and linha not in urls_vistas:
                urls_vistas.add(linha)
                posicao_txt = ordem_desejada[nome_canal]
                extinf_limpo = remover_grupo_extinf(extinf_atual)
                canais.append((posicao_txt, nome_canal, extinf_limpo, linha))
            extinf_atual = None
    return canais


def eh_conteudo_video(response: requests.Response, primeiros_bytes: bytes) -> bool:
    if not primeiros_bytes:
        return False
    content_type = response.headers.get("Content-Type", "").lower()
    if any(tipo in content_type for tipo in ("text/html", "application/json")):
        return False

    inicio = primeiros_bytes.lstrip()
    if inicio.startswith(b"#EXTM3U"):
        texto = inicio.decode("utf-8", errors="ignore")
        return "#EXTINF:" in texto or "#EXT-X-STREAM-INF:" in texto

    if b"\x47" in primeiros_bytes[:188]:
        return True
    if b"ftyp" in primeiros_bytes[:16]:
        return True
    if primeiros_bytes.startswith(b"\x1a\x45\xdf\xa3"):
        return True
    if primeiros_bytes.startswith(b"FLV"):
        return True

    tipos_video = ("video/", "application/vnd.apple.mpegurl", "application/x-mpegurl")
    return any(tipo in content_type for tipo in tipos_video)


def validar_canal(
    item: tuple[int, int, str, str, str]
) -> tuple[int, int, str, str, str] | None:
    pos_txt, pos_original, nome_canal, extinf, url = item
    for tentativa in range(2):
        try:
            with requests.get(url, headers=HEADERS, timeout=TIMEOUT, stream=True) as r:
                if r.status_code >= 400:
                    return None
                amostra = b""
                for chunk in r.iter_content(chunk_size=512):
                    amostra += chunk
                    if len(amostra) >= 1024:
                        break
                if not eh_conteudo_video(r, amostra):
                    return None
        except Exception:
            return None

        if tentativa == 0:
            time.sleep(PAUSA_RETENTATIVA)

    return (pos_txt, pos_original, nome_canal, extinf, url)


def main():
    ordem_desejada = carregar_filtro_txt(ARQUIVO_FILTRO)
    if not ordem_desejada:
        return

    print(
        f"1. Filtro carregado ({len(ordem_desejada)} canais ordenados de {ARQUIVO_FILTRO.name})."
    )
    print("2. Baixando lista...")
    linhas = baixar_lista(URL_LISTA)

    print("3. Filtrando canais exatos e removendo grupos...")
    selecionados = extrair_e_filtrar(linhas, ordem_desejada)
    total = len(selecionados)
    print(f"Links encontrados para testar: {total}")

    if total == 0:
        print("Nenhum canal correspondeu exatamente aos nomes do arquivo TXT.")
        return

    print("4. Validando vídeo (2 verificações por link)...")
    validos = []
    concluidos = 0

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futuros = [
            executor.submit(validar_canal, (pos_txt, idx, nome_canal, extinf, url))
            for idx, (pos_txt, nome_canal, extinf, url) in enumerate(selecionados)
        ]

        for futuro in as_completed(futuros):
            concluidos += 1
            resultado = futuro.result()
            if resultado:
                validos.append(resultado)

            porcentagem = (concluidos / total) * 100
            print(
                f"\rProgresso: {concluidos}/{total} ({porcentagem:.1f}%) | Links válidos: {len(validos)}",
                end="",
                flush=True,
            )

    # Ordena pela sequência do TXT e pela ordem de aparição original
    validos.sort(key=lambda item: (item[0], item[1]))

    # Remove canais duplicados (mantém apenas 1 link válido por nome de canal)
    canais_unicos_finais = []
    nomes_salvos = set()
    for _, _, nome_canal, extinf, url in validos:
        if nome_canal not in nomes_salvos:
            nomes_salvos.add(nome_canal)
            canais_unicos_finais.append((extinf, url))

    print()
    print(f"5. Salvando {len(canais_unicos_finais)} canais únicos em {ARQUIVO_SAIDA.name}...")
    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for extinf, url in canais_unicos_finais:
            f.write(f"{extinf}\n{url}\n")

    print("Concluído!")


if __name__ == "__main__":
    main()