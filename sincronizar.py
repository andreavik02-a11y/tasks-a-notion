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
COLUMNA_MADRE = "Proyecto o Actividad Grande"

def descargar_ultimo_respaldo():
    creds = service_account.Credentials.from_service_account_info(
        GOOGLE_CREDS_JSON, scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    service = build("drive", "v3", credentials=creds)
    
    resultados = service.files().list(
        q="name contains '.json' and trashed = false",
        orderBy="createdTime desc",
        pageSize=1,
        fields="files(id, name, createdTime)"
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

def obtener_esquema_db():
    res = requests.get(f"https://api.notion.com/v1/databases/{DATABASE_ID}", headers=headers).json()
    props = res.get("properties", {})
    
    tipo_etiquetas = props.get("Tipo de Tarea", {}).get("type", "select")
    
    # Detectar automáticamente el nombre exacto de la columna checkbox (ej. Terminado, Terminada, Hecho)
    col_checkbox = None
    for nombre, info in props.items():
        if info.get("type") == "checkbox":
            col_checkbox = nombre
            break
            
    # Detectar el nombre exacto del estado final (Completada vs Completado)
    estado_completado = "Completada"
    opciones_status = props.get("Estado", {}).get("status", {}).get("options", [])
    for op in opciones_status:
        if "complet" in op.get("name", "").lower() or "termin" in op.get("name", "").lower():
            estado_completado = op["name"]
            break

    return tipo_etiquetas, col_checkbox, estado_completado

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
tipo_col_etiquetas, col_checkbox, estado_completado = obtener_esquema_db()

listas = {}
for l in data_block.get("caldavCalendars", []):
    clave = l.get("uuid") or l.get("cdl_uuid") or l.get("id")
    if clave:
        listas[str(clave)] = l.get("name", "Personal")

for g in data_block.get("googleTaskLists", []):
    clave = g.get("remoteId") or g.get("id")
    if clave:
        listas[str(clave)] = g.get("title") or g.get("name", "Personal")

etiquetas_map = {}
for t in data_block.get("tagData", []):
    nombre_tag = t.get("name", "")
    for k in ["remoteId", "tagUid", "uuid", "id"]:
        if t.get(k) is not None:
            etiquetas_map[str(t[k])] = nombre_tag

todas_las_tareas = data_block.get("tasks", [])
mapa_tasks_a_notion = {}

def obtener_uuid_tarea(item):
    t = item["task"]
    caldav_info = item.get("caldavTasks", [])
    google_info = item.get("google", [])
    raw_id = (
        t.get("uuid")
        or (caldav_info[0].get("remoteId") if caldav_info else None)
        or (google_info[0].get("remoteId") if google_info else None)
        or (caldav_info[0].get("object") if caldav_info else None)
        or f"task_{t.get('id')}_{t.get('creationDate', '')}"
    )
    return str(raw_id)

def obtener_ref_padre(item):
    t = item["task"]
    google_info = item.get("google", [])
    caldav_info = item.get("caldavTasks", [])
    
    if caldav_info:
        c = caldav_info[0]
        for k in ["remoteParent", "parent", "parentUuid", "parentRemoteId"]:
            if c.get(k) and str(c[k]) != "0":
                return str(c[k])
    if google_info:
        g = google_info[0]
        for k in ["remoteParent", "parentRemoteId", "parent_remote_id", "parent", "parentUuid"]:
            if g.get(k) and str(g[k]) != "0":
                return str(g[k])
    if t.get("parentUuid"):
        return str(t["parentUuid"])
    if t.get("parent") and int(t["parent"]) > 0:
        return str(t["parent"])
    return None

def esta_completada(t):
    for campo in ["completed", "completionDate", "completedDate"]:
        val = t.get(campo)
        if isinstance(val, bool) and val:
            return True
        if isinstance(val, (int, float)) and val > 0:
            return True
        if isinstance(val, str) and val.strip() not in ("", "0", "false", "False", "None"):
            return True
    return False

def procesar_tarea(item, notion_parent_page_id=None):
    t = item["task"]
    caldav_info = item.get("caldavTasks", [])
    google_info = item.get("google", [])
    uuid = obtener_uuid_tarea(item)
    
    titulo = t.get("title", "Sin título")
    descripcion = t.get("notes", "") or ""
    hecho = esta_completada(t)
    prioridad = PRIORIDADES.get(t.get("priority"))

    nombre_lista = "Personal"
    if caldav_info:
        cal_id = str(caldav_info[0].get("calendar", ""))
        nombre_lista = listas.get(cal_id, "Personal")
    elif google_info:
        g_id = str(google_info[0].get("list", ""))
        nombre_lista = listas.get(g_id, "Personal")

    nombre_low = nombre_lista.lower()
    if nombre_low in ["personal", "lista predeterminada", "default list"]:
        categoria = "Personal"
        materia = "No Aplica"
    elif nombre_low.startswith(("curso -", "curso:", "idioma -", "hobby -")):
        categoria = "Cursos"
        materia = nombre_lista.split("-", 1)[-1].split(":", 1)[-1].strip()
    elif nombre_low.startswith(("trabajo -", "trabajo:", "chamba -")):
        categoria = "Trabajo"
        materia = nombre_lista.split("-", 1)[-1].split(":", 1)[-1].strip()
    else:
        categoria = "Universidad"
        materia = nombre_lista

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
        "Estado": {"status": {"name": estado_completado if hecho else "No iniciada"}},
        "Categoría": {"select": {"name": categoria}},
        "Materia": {"select": {"name": materia}},
        "Descripción": {"rich_text": [{"text": {"content": descripcion}}]},
        "ID_Tasks": {"rich_text": [{"text": {"content": uuid}}]}
    }

    if col_checkbox:
        propiedades[col_checkbox] = {"checkbox": hecho}

    if prioridad:
        propiedades["Prioridad"] = {"select": {"name": prioridad}}

    if nombres_etiquetas:
        if tipo_col_etiquetas == "multi_select":
            propiedades["Tipo de Tarea"] = {"multi_select": [{"name": e} for e in nombres_etiquetas]}
        else:
            propiedades["Tipo de Tarea"] = {"select": {"name": nombres_etiquetas[0]}}

    if notion_parent_page_id:
        propiedades[COLUMNA_MADRE] = {"relation": [{"id": notion_parent_page_id}]}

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
        if t.get("id") is not None:
            mapa_tasks_a_notion[str(t["id"])] = nueva_page_id
        if t.get("uuid"):
            mapa_tasks_a_notion[str(t["uuid"])] = nueva_page_id
        if caldav_info and caldav_info[0].get("remoteId"):
            mapa_tasks_a_notion[str(caldav_info[0]["remoteId"])] = nueva_page_id
    else:
        print(f"Error con tarea '{titulo}': {res.text}")

madres = []
hijas = []

for item in todas_las_tareas:
    if obtener_ref_padre(item):
        hijas.append(item)
    else:
        madres.append(item)

for m in madres:
    procesar_tarea(m)

for h in hijas:
    ref = obtener_ref_padre(h)
    notion_padre_id = mapa_tasks_a_notion.get(ref)
    procesar_tarea(h, notion_parent_page_id=notion_padre_id)
