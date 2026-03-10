import html
import json
import os
import subprocess
import sys
import time
import webbrowser

import requests
from fake_useragent import FakeUserAgentError, UserAgent
from requests_auth_aws_sigv4 import AWSSigV4
from tiktok_uploader.cookies import load_cookies_from_file, save_cookies_to_file
from tiktok_uploader.Config import Config
from tiktok_uploader.basics import eprint
from tiktok_uploader.bot_utils import *
from dotenv import load_dotenv

try:
    import browser_cookie3
except ImportError:
    browser_cookie3 = None


# Load environment variables
load_dotenv()

# Constants
_UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/68.0.3440.106 Safari/537.36'


NORMAL_BROWSER_TARGETS = [
    {"label": "Chrome", "app": "Google Chrome", "loader": "chrome"},
    {"label": "Brave", "app": "Brave Browser", "loader": "brave"},
    {"label": "Arc", "app": "Arc", "loader": "arc"},
    {"label": "Edge", "app": "Microsoft Edge", "loader": "edge"},
    {"label": "Chromium", "app": "Chromium", "loader": "chromium"},
]


def _browser_app_exists(app_name):
    return any(
        os.path.exists(path)
        for path in (
            f"/Applications/{app_name}.app",
            os.path.expanduser(f"~/Applications/{app_name}.app"),
        )
    )


def _pick_normal_browser():
    for target in NORMAL_BROWSER_TARGETS:
        if hasattr(browser_cookie3, target["loader"]) and _browser_app_exists(target["app"]):
            return target
    for target in NORMAL_BROWSER_TARGETS:
        if hasattr(browser_cookie3, target["loader"]):
            return target
    return None


def _open_normal_browser(url, target):
    if sys.platform == "darwin" and target and target.get("app"):
        subprocess.run(["open", "-a", target["app"], url], check=True)
        return
    webbrowser.open(url)


def _cookie_to_dict(cookie):
    item = {
        "name": cookie.name,
        "value": cookie.value,
        "domain": cookie.domain,
        "path": cookie.path or "/",
        "secure": bool(cookie.secure),
    }
    if cookie.expires is not None:
        item["expiry"] = int(cookie.expires)
    if getattr(cookie, "_rest", None):
        if "HttpOnly" in cookie._rest:
            item["httpOnly"] = True
        same_site = cookie._rest.get("SameSite")
        if same_site:
            item["sameSite"] = same_site
    return item


def _load_tiktok_cookies_from_browser(target):
    if browser_cookie3 is None:
        raise RuntimeError("browser-cookie3 nao instalado")
    loader = getattr(browser_cookie3, target["loader"], None)
    if loader is None:
        raise RuntimeError(f"Leitor de cookies nao disponivel para {target['label']}")
    jar = loader(domain_name=".tiktok.com")
    cookies = []
    seen = set()
    for cookie in jar:
        if "tiktok.com" not in cookie.domain:
            continue
        key = (cookie.domain, cookie.path, cookie.name)
        if key in seen:
            continue
        seen.add(key)
        cookies.append(_cookie_to_dict(cookie))
    return cookies


def _set_session_cookies(session, cookies):
    for cookie in cookies:
        name = cookie.get("name")
        value = cookie.get("value")
        if not name or value is None:
            continue
        session.cookies.set(
            name,
            value,
            domain=cookie.get("domain") or ".tiktok.com",
            path=cookie.get("path") or "/",
        )


def _extract_studio_csrf(page_text):
    decoded = html.unescape(page_text or "")
    marker = 'csrfToken\\\\\\":\\\\\\"'
    if marker not in decoded:
        return None
    return decoded.split(marker, 1)[1].split('\\\\\\",\\\\\\"', 1)[0]


def _request_json(response):
    try:
        return response.json()
    except ValueError:
        return None


def _summarize_api_error(stage, response):
    payload = _request_json(response)
    if isinstance(payload, dict):
        status_code = payload.get("status_code")
        status_msg = payload.get("status_msg") or payload.get("message") or ""
        if status_code is not None:
            details = f"{stage} falhou (status_code={status_code}"
            if status_msg:
                details += f", status_msg={status_msg}"
            details += ")"
            return details
    body = (response.text or "").strip().replace("\n", " ")
    if len(body) > 220:
        body = body[:220] + "..."
    return f"{stage} falhou (http={response.status_code}, body={body or '<empty>'})"


def _studio_context(session):
    url = "https://www.tiktok.com/tiktokstudio/upload?from=webapp"
    response = session.get(url, timeout=30)
    if response.status_code != 200:
        return {"csrf_token": None, "auth_failed": False, "response": response}
    page_text = response.text or ""
    return {
        "csrf_token": _extract_studio_csrf(page_text),
        "auth_failed": "authentication failed" in page_text.lower(),
        "response": response,
    }


def login(login_name: str):
    cookies = load_cookies_from_file(f"tiktok_session-{login_name}")
    session_cookie = next((c for c in cookies if c["name"] == "sessionid"), None)
    if session_cookie is not None:
        print("Unnecessary login: session already saved!")
        return session_cookie["value"]

    target = _pick_normal_browser()
    if target is None:
        raise RuntimeError("Nao encontrei um navegador Chromium normal instalado (Chrome/Brave/Arc/Edge)")

    login_url = os.getenv("TIKTOK_LOGIN_URL") or "https://www.tiktok.com/login"
    print(f"Abrindo {target['label']} normal para login no TikTok...")
    _open_normal_browser(login_url, target)
    print("Conclua o login no navegador. Aguardando captura do sessionid...")

    started_at = time.time()
    while time.time() - started_at <= 900:
        try:
            session_cookies = _load_tiktok_cookies_from_browser(target)
        except Exception as exc:
            raise RuntimeError(f"Falha ao ler cookies do {target['label']}: {exc}") from exc

        session_cookie = next((c for c in session_cookies if c["name"] == "sessionid"), None)
        if session_cookie is not None:
            save_cookies_to_file(session_cookies, f"tiktok_session-{login_name}")
            print("Account successfully saved.")
            return session_cookie["value"]
        time.sleep(2)

    raise RuntimeError(f"Tempo limite do login atingido sem capturar cookie do {target['label']}")


# Local Code...
def upload_video(session_user, video, title, schedule_time=0, allow_comment=1, allow_duet=0, allow_stitch=0, visibility_type=0, brand_organic_type=0, branded_content_type=0, ai_label=0, proxy=None):
	try:
		user_agent = UserAgent().random
	except FakeUserAgentError as e:
		user_agent = _UA
		print("[-] Could not get random user agent, using default")

	cookies = load_cookies_from_file(f"tiktok_session-{session_user}")
	session_id = next((c["value"] for c in cookies if c["name"] == 'sessionid'), None)
	dc_id = next((c["value"] for c in cookies if c["name"] == 'tt-target-idc'), None)
	
	if not session_id:
		raise RuntimeError("Nenhum sessionid do TikTok foi encontrado. Refaca o login da conta no painel.")
	if not dc_id:
		print("[WARNING]: Please login, tiktok datacenter id must be allocated, or may fail")
		dc_id = "useast2a"
	print("User successfully logged in.")
	print(f"Tiktok Datacenter Assigned: {dc_id}")
	
	print("Uploading video...")
	# Parameter validation,
	if schedule_time and (schedule_time > 864000 or schedule_time < 900):
		print("[-] Cannot schedule video in more than 10 days or less than 20 minutes")
		return False
	if len(title) > 2200:
		print("[-] The title has to be less than 2200 characters")
		return False
	if schedule_time != 0 and visibility_type == 1:
		print("[-] Private videos cannot be uploaded with schedule")
		return False

	# Check video length - 1 minute max, takes too long to run this.


	# Creating Session
	session = requests.Session()
	_set_session_cookies(session, cookies)
	session.cookies.set("sessionid", session_id, domain=".tiktok.com")
	session.cookies.set("tt-target-idc", dc_id, domain=".tiktok.com")
	session.verify = True

	headers = {
		'User-Agent': user_agent,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7',
		'Origin': 'https://www.tiktok.com',
		'Referer': 'https://www.tiktok.com/tiktokstudio/upload?from=webapp',
	}
	session.headers.update(headers)

	# Setting proxy if provided.
	if proxy:
		session.proxies = {
			"http": proxy,
			"https": proxy
		}

	studio = _studio_context(session)
	studio_csrf = studio["csrf_token"]
	if studio.get("auth_failed"):
		print("[WARNING] TikTok Studio retornou 'authentication failed' ao abrir a pagina de upload.")
	if studio_csrf:
		session.headers["tt-csrf-token"] = studio_csrf

	creation_id = generate_random_string(21, True)
	project_url = f"https://www.tiktok.com/api/v1/web/project/create/?creation_id={creation_id}&type=1&aid=1988"
	project_response = session.post(project_url, timeout=30)
	project_data = _request_json(project_response) or {}
	project_info = project_data.get("project") if isinstance(project_data, dict) else None
	if project_response.status_code != 200:
		raise RuntimeError(_summarize_api_error("Criacao do projeto no TikTok Studio", project_response))
	if not project_info:
		print(f"[WARNING] Projeto do Studio nao foi criado: {_summarize_api_error('Criacao do projeto no TikTok Studio', project_response)}")

	video_id, session_key, upload_id, crcs, upload_host, store_uri, video_auth, aws_auth = upload_to_tiktok(video, session)

	url = f"https://{upload_host}/{store_uri}?uploadID={upload_id}&phase=finish&uploadmode=part"
	headers = {
		"Authorization": video_auth,
		"Content-Type": "text/plain;charset=UTF-8",
	}
	data = ",".join([f"{i + 1}:{crcs[i]}" for i in range(len(crcs))])

	if proxy:
		r = requests.post(url, headers=headers, data=data, proxies=session.proxies)
		if not assert_success(url, r):
			return False
	else:
		r = requests.post(url, headers=headers, data=data)
		if not assert_success(url, r):
			return False
	#
	# url = f"https://www.tiktok.com/top/v1?Action=CommitUploadInner&Version=2020-11-19&SpaceName=tiktok"
	# data = '{"SessionKey":"' + session_key + '","Functions":[{"name":"GetMeta"}]}'

	# ApplyUploadInner
	url = f"https://www.tiktok.com/top/v1?Action=CommitUploadInner&Version=2020-11-19&SpaceName=tiktok"
	data = '{"SessionKey":"' + session_key + '","Functions":[{"name":"GetMeta"}]}'

	r = session.post(url, auth=aws_auth, data=data)
	if not assert_success(url, r):
		return False

	# publish video
	url = "https://www.tiktok.com"
	headers = {
		"user-agent": user_agent
	}

	r = session.head(url, headers=headers)
	if not assert_success(url, r):
		return False

	headers = {
		"content-type": "application/json",
		"user-agent": user_agent,
		"origin": "https://www.tiktok.com",
		"referer": "https://www.tiktok.com/tiktokstudio/upload?from=webapp",
	}
	if studio_csrf:
		headers["tt-csrf-token"] = studio_csrf
	brand = ""

	if brand and brand[-1] == ",":
		brand = brand[:-1]
	markup_text, text_extra = convert_tags(title, session)



	# Added for showing history of data changes...

	# When uploading fails please check data payload is correct...

	# data = {
	# 	"upload_param": {
	# 		"video_param": {
	# 			"text": title,
	# 			"text_extra": text_extra,
	# 			"markup_text": markup_text,
	# 			"poster_delay": 0,
	# 		},
	# 		"visibility_type": visibility_type,
	# 		"allow_comment": allow_comment,
	# 		"allow_duet": allow_duet,
	# 		"allow_stitch": allow_stitch,
	# 		"sound_exemption": 0,
	# 		"geofencing_regions": [],
	# 		"creation_id": creation_id,
	# 		"is_uploaded_in_batch": False,
	# 		"is_enable_playlist": False,
	# 		"is_added_to_playlist": False,
	# 		"tcm_params": '{"commerce_toggle_info":' + brand + "}",
	# 		"aigc_info": {
	# 			"aigc_label_type": ai_label
	# 		}
	# 	},
	# 	"project_id": project_id,
	# 	"draft": "",
	# 	"single_upload_param": [],
	# 	"video_id": video_id,
	# 	"creation_id": creation_id,
	# }


	# data = {
	# 	"post_common_info": {
	# 		"creation_id": creation_id,
	# 		"enter_post_page_from": 1,
	# 		"post_type": 3
	# 	},
	# 	"feature_common_info_list": [
	# 		{
	# 			"geofencing_regions": [],
	# 			"playlist_name": "",
	# 			"playlist_id": "",
	# 			"tcm_params": "{\"commerce_toggle_info\":{}}",
	# 			"sound_exemption": 0,
	# 			"anchors": [],
	# 			"vedit_common_info": {
	# 				"draft": "",
	# 				"video_id": video_id
	# 			},
	# 			"privacy_setting_info": {
	# 				"visibility_type": 0,
	# 				"allow_duet": 1,
	# 				"allow_stitch": 1,
	# 				"allow_comment": 1
	# 			},
	# 			"schedule_time": schedule_time + int(time.time())
	# 		}
	# 	],
	# 	"single_post_req_list": [
	# 		{
	# 			"batch_index": 0,
	# 			"video_id": video_id,
	# 			"is_long_video": 0,
	# 			"single_post_feature_info": {
	# 				"text": title,
	# 				"text_extra": text_extra,
	# 				"markup_text": title,
	# 				"music_info": {},
	# 				"poster_delay": 0,
	# 			}
	# 		}
	# 	]
	# }


	data = {
		"post_common_info": {
			"creation_id": creation_id,
			"enter_post_page_from": 1,
			"post_type": 3
		},
		"feature_common_info_list": [
			{
				"geofencing_regions": [],
				"playlist_name": "",
				"playlist_id": "",
				"tcm_params": "{\"commerce_toggle_info\":{}}",
				"sound_exemption": 0,
				"anchors": [],
				"vedit_common_info": {
					"draft": "",
					"video_id": video_id
				},
				"privacy_setting_info": {
					"visibility_type": visibility_type,
					"allow_duet": allow_duet,
					"allow_stitch": allow_stitch,
					"allow_comment": allow_comment
				}
			}
		],
		"single_post_req_list": [
			{
				"batch_index": 0,
				"video_id": video_id,
				"is_long_video": 0,
				"single_post_feature_info": {
					"text": title,
					"text_extra": text_extra,
					"markup_text": markup_text,
					"music_info": {},
					"poster_delay": 0,
				}
			}
		]
	}


	# Add schedule_time to the payload if it's provided
	if schedule_time > 0:
		data["feature_common_info_list"][0]["schedule_time"] = schedule_time + int(time.time())
	
	uploaded = False
	while True:
		mstoken = session.cookies.get("msToken")
		# xbogus = subprocess_jsvmp(os.path.join(os.getcwd(), "tiktok_uploader", "./x-bogus.js"), user_agent, f"app_name=tiktok_web&channel=tiktok_web&device_platform=web&aid=1988&msToken={mstoken}")
		# /tiktok/web/project/post/v1/
		js_path = os.path.join(os.getcwd(), "tiktok_uploader", "tiktok-signature", "browser.js")
		sig_url = f"https://www.tiktok.com/api/v1/web/project/post/?app_name=tiktok_web&channel=tiktok_web&device_platform=web&aid=1988&msToken={mstoken}"
		signatures = subprocess_jsvmp(js_path, user_agent, sig_url)
		if signatures is None:
			print("[-] Failed to generate signatures")
			return False

		try:
			tt_output = json.loads(signatures)["data"]
		except (json.JSONDecodeError, KeyError) as e:
			print(f"[-] Failed to parse signature data: {str(e)}")
			return False

		project_post_dict = {
			"app_name": "tiktok_web",
			"channel": "tiktok_web",
			"device_platform": "web",
			"aid": 1988,
			"msToken": mstoken,
			"X-Bogus": tt_output["x-bogus"],
			"_signature": tt_output["signature"],
			# "X-TT-Params": tt_output["x-tt-params"],  # not needed rn.
		}

		# url = f"https://www.tiktok.com/api/v1/web/project/post/"
		url = f"https://www.tiktok.com/tiktok/web/project/post/v1/"
		r = session.request("POST", url, params=project_post_dict, data=json.dumps(data), headers=headers)
		if not assertSuccess(url, r):
			raise RuntimeError(_summarize_api_error("Publicacao do video", r))

		response_data = _request_json(r) or {}
		if response_data.get("status_code") == 0:
			print(f"Published successfully {'| Scheduled for ' + str(schedule_time) if schedule_time else ''}")
			uploaded = True
			break
		else:
			raise RuntimeError(_summarize_api_error("Publicacao do video", r))
		#
		# try:
		# 	if r.json()["status_msg"] == "You are posting too fast. Take a rest.":
		# 		print("[-] You are posting too fast, try later again")
		# 		return False
		# 	print(r.json())
		# 	uploaded = True
		# 	break
		# except Exception as e:
		# 	print("[-] Waiting for TikTok to process video...")
		# 	time.sleep(1.5)  # wait 1.5 seconds before asking again.
	if not uploaded:
		print("[-] Could not upload video")
		return False
	return True
	# Check if video uploaded successfully (Tiktok has changed endpoint for this)
	# url = f"https://www.tiktok.com/api/v1/web/project/list/?aid=1988"
	#
	# r = session.get(url)
	# if not assert_success(url, r):
	# 	return False
	# # print(r.json()["infos"])
	# for j in r.json()["infos"]:
	# 	try:
	# 		if j["creationID"] == creation_id:
	# 			if j["tasks"][0]["status_msg"] == "Y project task init" or j["tasks"][0]["status_msg"] == "Success":
	# 				print("[+] Video uploaded successfully.")
	# 				return True
	# 			print(f"[-] Video could not be uploaded: {j['tasks'][0]['status_msg']}")
	# 			return False
	# 	except KeyError:
	# 		print("[-] Video could not be uploaded")
	# 		print("Response ", j)


def upload_to_tiktok(video_file, session):
	url = "https://www.tiktok.com/api/v1/video/upload/auth/?aid=1988"
	r = session.get(url)
	if not assert_success(url, r):
		return False

	aws_auth = AWSSigV4(
		"vod",
		region="ap-singapore-1",
		aws_access_key_id=r.json()["video_token_v5"]["access_key_id"],
		aws_secret_access_key=r.json()["video_token_v5"]["secret_acess_key"],
		aws_session_token=r.json()["video_token_v5"]["session_token"],
	)
	with open(os.path.join(os.getcwd(), Config.get().videos_dir, video_file), "rb") as f:
		video_content = f.read()
	file_size = len(video_content)
	url = f"https://www.tiktok.com/top/v1?Action=ApplyUploadInner&Version=2020-11-19&SpaceName=tiktok&FileType=video&IsInner=1&FileSize={file_size}&s=g158iqx8434"

	r = session.get(url, auth=aws_auth)
	if not assert_success(url, r):
		return False

	# upload chunks
	upload_node = r.json()["Result"]["InnerUploadAddress"]["UploadNodes"][0]
	video_id = upload_node["Vid"]
	store_uri = upload_node["StoreInfos"][0]["StoreUri"]
	video_auth = upload_node["StoreInfos"][0]["Auth"]
	upload_host = upload_node["UploadHost"]
	session_key = upload_node["SessionKey"]
	chunk_size = 5242880
	chunks = []
	i = 0
	while i < file_size:
		chunks.append(video_content[i: i + chunk_size])
		i += chunk_size
	crcs = []
	upload_id = str(uuid.uuid4())
	for i in range(len(chunks)):
		chunk = chunks[i]
		crc = crc32(chunk)
		crcs.append(crc)
		url = f"https://{upload_host}/{store_uri}?partNumber={i + 1}&uploadID={upload_id}&phase=transfer"
		headers = {
			"Authorization": video_auth,
			"Content-Type": "application/octet-stream",
			"Content-Disposition": 'attachment; filename="undefined"',
			"Content-Crc32": crc,
		}

		r = session.post(url, headers=headers, data=chunk)

	return video_id, session_key, upload_id, crcs, upload_host, store_uri, video_auth, aws_auth




if __name__ == "__main__":
	# Testing login function
	# login("test")
	ms_token = ""
	# path = os.path.join(os.getcwd(), "./x-bogus.js")
	# print(path)
	# print(user_agent)
	base_url = "https://www.tiktok.com/api/v1/web/project/post/"
	url = f"?app_name=tiktok_web&channel=tiktok_web&device_platform=web&aid=1988&msToken={ms_token}"
	# xbogus = subprocess_jsvmp(path, user_agent, url)
	# print(xbogus)

	path = os.path.join(os.getcwd(), "tiktok-signature", "browser.js")
	proc = subprocess.Popen(['node', path , base_url+url, "agent123"], stdout=subprocess.PIPE)
	output = proc.stdout.read().decode('utf-8')
	json_output = json.loads(output)["data"]
	print(json_output)
	print(f""
	      f"X-Bogus: {json_output['x-bogus']}\n"
	      f"Signature: {json_output['signature']}\n"
	      f"Signed URL: {json_output['signed_url']}\n"
	      f"X TT Params: {json_output['x-tt-params']}\n"
		  f"User Agent: {json_output['navigator']['user_agent']}\n"
	      f"")
