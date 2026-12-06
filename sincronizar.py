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

def obtener_tipo_propiedad(nombre_prop):
    res = requests.get(f"https://api.notion.com/v1/databases/{DATABASE_ID}", headers=headers).json()
    return res.get("properties", {}).get(nombre_prop, {}).get("type", "select")

def buscar_pagina_existente(task_uuid):
    if not task_uuid:
        return None
    url = f"https://api.notion.com/v1/databases/{DATABASE_ID}/query"
    query = {"filter": {"property": "ID_Tasks", "rich_text": {"equals": task_uuid}}}
    res = requests.post(url, headers=headers, json=query).json()
    resultados = res.get("results", [])
    return resultados[0]["id"] if resultados else None

datos = descargar_ultimo_respaldo()
data_block = datos.get("data", {})
tipo_col_etiquetas = obtener_tipo_propiedad("Tipo de Tarea")

# Mapear listas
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
    for k in ["remoteId", "tagUid", "uuid", "id"]:
        if t.get(k):
            etiquetas_map[str(t[k])] = t.get("name", "")

# Agrupar subtareas por tarea madre
todas_las_tareas = data_block.get("tasks", [])
subtareas_por_padre = {}
tareas_principales = []

for item in todas_las_tareas:
    t = item["task"]
    padre_id = t.get("parent") or 0
    if padre_id and padre_id > 0:
        subtareas_por_padre.setdefault(padre_id, []).append(t)
    else:
        tareas_principales.append(item)

for item in tareas_principales:
    t = item["task"]
    caldav_info = item.get("caldavTasks", [])
    
    # Generar ID único garantizado
    raw_id = (
        t.get("uuid")
        or (caldav_info[0].get("remoteId") if caldav_info else None)
        or (caldav_info[0].get("object") if caldav_info else None)
        or f"task_{t.get('id')}_{t.get('creationDate', '')}"
    )
    uuid = str(raw_id)
    
    titulo = t.get("title", "Sin título")
    descripcion = t.get("notes", "") or ""
    
    # Añadir subtareas a la descripción si existen
    id_interno = t.get("id")
    if id_interno in subtareas_por_padre:
        lineas_sub = []
        for sub in subtareas_por_padre[id_interno]:
            check = "☑" if (sub.get("completed", 0) or 0) > 0 else "☐"
            lineas_sub.append(f"{check} {sub.get('title', '')}")
        bloque_sub = "Subtareas:\n" + "\n".join(lineas_sub)
        descripcion = f"{descripcion}\n\n{bloque_sub}".strip()

    hecho = (t.get("completed", 0) or 0) > 0
    prioridad = PRIORIDADES.get(t.get("priority"))

    # Detectar lista/proyecto
    nombre_lista = "Personal"
    google_info = item.get("google", [])
    if caldav_info:
        cal_id = str(caldav_info[0].get("calendar", ""))
        nombre_lista = listas.get(cal_id, "Personal")
    elif google_info:
        g_id = str(google_info[0].get("list", ""))
        nombre_lista = listas.get(g_id, "Personal")

    if nombre_lista.lower() in ["personal", "lista predeterminada", "default list"]:
        categoria = "Personal"
        materia = "No Aplica"
    else:
        categoria = "Universidad"
        materia = nombre_lista

    # Extraer todas las etiquetas de la tarea
    nombres_etiquetas = []
    for tag_obj in item.get("tags", []):
        for k in ["tagUid", "tag_uid", "remoteId", "id"]:
            val = tag_obj.get(k)
            if val and str(val) in etiquetas_map:
                nombres_etiquetas.append(etiquetas_map[str(val)])
                break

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

    if nombres_etiquetas:
        if tipo_col_etiquetas == "multi_select":
            propiedades["Tipo de Tarea"] = {"multi_select": [{"name": e} for e in nombres_etiquetas]}
        else:
            propiedades["Tipo de Tarea"] = {"select": {"name": nombres_etiquetas[0]}}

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
