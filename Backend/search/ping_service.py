import asyncio
import platform


async def check_ip_active(ip_adress: str) -> bool:
    """
    Ping ICMP — vérifie que l'IP est joignable sur le réseau.
    ⚠️ Limitation : retourne True dès que l'hôte est en ligne, MÊME si
    l'application "device" (script Termux, agent IoT…) n'est pas démarrée.
    Pour un check « le service tourne-t-il ? », utiliser plutôt
    `check_device_alive()` qui frappe un endpoint HTTP applicatif.
    """
    if not ip_adress:
        return False

    ip_adress = ip_adress.strip()
    param = '-n' if platform.system().lower() == 'windows' else '-c'
    timeout_param = '-w' if platform.system().lower() == 'windows' else '-W'
    command = ['ping', param, '1', timeout_param, '1', ip_adress]

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await process.wait()
        return process.returncode == 0
    except Exception as e:
        print(f"Erreur de ping pour l'IP {ip_adress}: {str(e)}")
        return False


async def check_device_alive(
    ip_adress: str,
    port: int = 9000,
    path: str = "/health",
    timeout: float = 3.0,
) -> bool:
    """
    Probe applicatif — frappe `GET http://{ip}:{port}{path}` (par défaut le
    `/health` du device_agent / script Termux). Retourne True si le service
    répond avec un 2xx ; False sinon (timeout, refus de connexion, 4xx/5xx).

    Pourquoi c'est mieux qu'un ping ICMP pour la démo :
        - Quand on tue le script Termux qui simule l'imprimante (Ctrl+C),
          le téléphone reste sur le Wi-Fi → ping ICMP passe TOUJOURS →
          l'objet reste « Disponible » à tort.
        - GET /health ne réussit QUE si le script tourne effectivement.
          Arrêt du script → connexion refusée → l'objet bascule en Panne.

    On utilise httpx en async pour ne pas bloquer le loop FastAPI. Timeout
    court (3 s) car on appelle ça toutes les 30 s — pas de luxe de blocage.
    """
    if not ip_adress:
        return False
    try:
        import httpx  # import paresseux : libère le module si la lib manque
    except ImportError:
        # Si httpx pas disponible, on retombe sur le ping ICMP — moins précis
        # mais au moins ça ne crash pas.
        return await check_ip_active(ip_adress)

    url = f"http://{ip_adress.strip()}:{port}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url)
            return 200 <= resp.status_code < 300
    except Exception:
        return False
