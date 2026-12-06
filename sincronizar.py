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

def obtener_info_db():
    res = requests.get(f"https://api.notion.com/v1/databases/{DATABASE_ID}", headers=headers).json()
    props = res.get("properties", {})
    tipo_etiquetas = props.get("Tipo de Tarea", {}).get("type", "select")
    # Detectar el nombre exacto de la columna de relación padre para sub-ítems
    prop_padre = None
    for nombre, info in props.items():
        if info.get("type") == "relation" and info.get("relation", {}).get("database_id") == DATABASE_ID:
            if "proyecto" in nombre.lower() or "parent" in nombre.lower() or "padre" in nombre.lower():
                prop_padre = nombre
                break
    return tipo_etiquetas, prop_padre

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
tipo_col_etiquetas, prop_relacion_padre = obtener_info_db()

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
    nombre_tag = t.get("name", "")
    for k in ["remoteId", "tagUid", "uuid", "id"]:
        if t.get(k) is not None:
            etiquetas_map[str(t[k])] = nombre_tag

todas_las_tareas = data_block.get("tasks", [])

# Guardar mapa de ID interno / UUID de Tasks -> Page ID de Notion
mapa_tasks_a_notion = {}

def obtener_uuid_tarea(item):
    t = item["task"]
    caldav_info = item.get("caldavTasks", [])
    raw_id = (
        t.get("uuid")
        or (caldav_info[0].get("remoteId") if caldav_info else None)
        or (caldav_info[0].get("object") if caldav_info else None)
        or f"task_{t.get('id')}_{t.get('creationDate', '')}"
    )
    return str(raw_id)

def procesar_tarea(item, notion_parent_page_id=None):
    t = item["task"]
    caldav_info = item.get("caldavTasks", [])
    uuid = obtener_uuid_tarea(item)
    
    titulo = t.get("title", "Sin título")
    descripcion = t.get("notes", "") or ""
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

    # Extraer todas las etiquetas
    nombres_etiquetas = []
    for tag_obj in item.get("tags", []):
        if tag_obj.get("name"):
            nombres_etiquetas.append(tag_obj["name"])
            continue
        for k in ["tagUid", "tag_uid", "remoteId", "uuid", "id"]:
            val = tag_obj.get(k)
            if val is not None and str(val) in etiquetas_map:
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

    # Si es subtarea y encontramos la columna de relación padre en Notion, vincularla
    if notion_parent_page_id and prop_relacion_padre:
        propiedades[prop_relacion_padre] = {"relation": [{"id": notion_parent_page_id}]}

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
    
    if res.status_code in (200, 201):
        nueva_page_id = res.json()["id"]
        mapa_tasks_a_notion[uuid] = nueva_page_id
        if t.get("id"):
            mapa_tasks_a_notion[str(t["id"])] = nueva_page_id
    else:
        print(f"Error con tarea '{titulo}': {res.text}")

# Separar tareas madre de subtareas (revisando tanto parent numérico como parentUuid)
madres = []
hijas = []

for item in todas_las_tareas:
    t = item["task"]
    parent_num = t.get("parent") or 0
    parent_uuid = t.get("parentUuid") or ""
    if (parent_num and parent_num > 0) or parent_uuid:
        hijas.append(item)
    else:
        madres.append(item)

# Paso 1: Sincronizar tareas madre
for m in madres:
    procesar_tarea(m)

# Paso 2: Sincronizar subtareas vinculándolas a su tarea madre en Notion
for h in hijas:
    t = h["task"]
    ref_padre = str(t.get("parentUuid") or t.get("parent") or "")
    notion_padre_id = mapa_tasks_a_notion.get(ref_padre)
    procesar_tarea(h, notion_parent_page_id=notion_padre_id)
