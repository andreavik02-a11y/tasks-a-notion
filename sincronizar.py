import os
import json
import requests
from datetime import datetime, timezone
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
import io

NOTION_TOKEN = os.environ["NOTION_TOKEN"]
DATABASE_ID = os.environ["DATABASE_ID"]
GOOGLE_CREDS_JSON = json.loads(os.environ["GOOGLE_CREDENTIALS"])

headers = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Content-Type": "application/json",
    "Notion-Version": "2022-06-28"
}

PRIORIDADES = {0: "A", 1: "B", 2: "C"}

def descargar_ultimo_respaldo():
    creds = service_account.Credentials.from_service_account_info(
        GOOGLE_CREDS_JSON, scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    service = build("drive", "v3", credentials=creds)
    
    resultados = service.files().list(
        q="name contains '.json' and trashed = false",
        orderBy="modifiedTime desc",
        pageSize=1,
        fields="files(id, name)"
    ).execute()
    
    archivos = resultados.get("files", [])
    if not archivos:
        raise Exception("No se encontró ningún archivo de respaldo .json en Drive.")
    
    request = service.files().get_media(fileId=archivos[0]["id"])
    fh = io.BytesIO()
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    
    fh.seek(0)
    return json.loads(fh.read().decode("utf-8"))

def buscar_pagina_existente(task_uuid):
    url = f"https://api.notion.com/v1/databases/{DATABASE_ID}/query"
    query = {"filter": {"property": "ID_Tasks", "rich_text": {"equals": task_uuid}}}
    res = requests.post(url, headers=headers, json=query).json()
    resultados = res.get("results", [])
    return resultados[0]["id"] if resultados else None

datos = descargar_ultimo_respaldo()
data_block = datos.get("data", {})

# Mapear listas (soporta tanto CalDAV/local como Google Tasks)
listas = {}
for l in data_block.get("caldavCalendars", []):
    clave = l.get("uuid") or l.get("cdl_uuid") or l.get("id")
    if clave:
        listas[str(clave)] = l.get("name", "Personal")

for g in data_block.get("googleTaskLists", []):
    clave = g.get("remoteId") or g.get("id")
    if clave:
        listas[str(clave)] = g.get("title") or g.get("name", "Personal")

# Mapear etiquetas
etiquetas_map = {}
for t in data_block.get("tagData", []):
    clave = t.get("remoteId") or t.get("id")
    if clave:
        etiquetas_map[str(clave)] = t.get("name", "")

for item in data_block.get("tasks", []):
    t = item["task"]
    uuid = str(t.get("uuid") or t.get("id", ""))
    titulo = t.get("title", "Sin título")
    descripcion = t.get("notes", "") or ""
    hecho = (t.get("completed", 0) or 0) > 0
    prioridad = PRIORIDADES.get(t.get("priority"))

    # Detectar nombre de la lista/proyecto
    nombre_lista = "Personal"
    caldav_info = item.get("caldavTasks", [])
    google_info = item.get("google", [])
    
    if caldav_info:
        cal_id = str(caldav_info[0].get("calendar", ""))
        nombre_lista = listas.get(cal_id, "Personal")
    elif google_info:
        g_id = str(google_info[0].get("list", ""))
        nombre_lista = listas.get(g_id, "Personal")

    # Regla actualizada: Personal/Lista predeterminada vs. Universidad
    if nombre_lista.lower() in ["personal", "lista predeterminada", "default list"]:
        categoria = "Personal"
        materia = "No Aplica"
    else:
        categoria = "Universidad"
        materia = nombre_lista

    tags_tarea = item.get("tags", [])
    tipo_tarea = None
    if tags_tarea:
        tag_id = str(tags_tarea[0].get("tagUid") or tags_tarea[0].get("tag_uid", ""))
        tipo_tarea = etiquetas_map.get(tag_id)

    propiedades = {
        "Actividad": {"title": [{"text": {"content": titulo}}]},
        "Hecho": {"checkbox": hecho},
        "Estado": {"status": {"name": "Completada" if hecho else "No iniciada"}},
        "Categoría": {"select": {"name": categoria}},
        "Materia": {"select": {"name": materia}},
        "Descripción": {"rich_text": [{"text": {"content": descripcion}}]},
        "ID_Tasks": {"rich_text": [{"text": {"content": uuid}}]}
    }

    if prioridad:
        propiedades["Prioridad"] = {"select": {"name": prioridad}}

    if tipo_tarea:
        propiedades["Tipo de Tarea"] = {"select": {"name": tipo_tarea}}

    due_ts = t.get("dueDate", 0)
    if due_ts and due_ts > 0:
        fecha_iso = datetime.fromtimestamp(due_ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        propiedades["Fecha de Entrega"] = {"date": {"start": fecha_iso}}

    page_id = buscar_pagina_existente(uuid)
    if page_id:
        res = requests.patch(f"https://api.notion.com/v1/pages/{page_id}", headers=headers, json={"properties": propiedades})
    else:
        res = requests.post("https://api.notion.com/v1/pages", headers=headers, json={
            "parent": {"database_id": DATABASE_ID},
            "properties": propiedades
        })
    
    if res.status_code not in (200, 201):
        print(f"Error con tarea '{titulo}': {res.text}")
