
import json, subprocess, os, time

JOBS = [{"slug": "why-ocean-is-salty", "title": "Why Is the Ocean Salty? #Shorts", "publish_at": "2026-12-20T07:00:00Z", "video_file": "sk-why-ocean-is-salty-9x16.mp4", "thumb_file": "sk-why-ocean-is-salty-9x16.jpg", "video_url": "https://raw.githubusercontent.com/theshopadman-cmd/gemini-youtube-automation/tmp-yt-upload-20261219/.tmp-yt-upload/sk-why-ocean-is-salty-9x16.mp4", "thumb_url": "https://raw.githubusercontent.com/theshopadman-cmd/gemini-youtube-automation/tmp-yt-upload-20261219/.tmp-yt-upload/sk-why-ocean-is-salty-9x16.jpg", "metadata": {"snippet": {"title": "Why Is the Ocean Salty? #Shorts", "description": "Swim in the sea and you taste salt. Where did it all come from?\n\nHand-drawn stick-figure answers to the questions you never thought to ask. New DoodleWhy shorts every day.\n\n#Shorts #Stickman #HandDrawn #Why #DidYouKnow", "tags": ["ocean", "salty", "shorts", "stickman", "hand drawn", "why", "facts", "did you know", "doodlewhy", "explained"], "categoryId": "27", "defaultLanguage": "en", "defaultAudioLanguage": "en"}, "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "publishAt": "2026-12-20T07:00:00Z"}}}]
PAUSE_SECONDS = 8

def _as_dict(resp):
    for attr in ("data", "response_data", "response"):
        v = getattr(resp, attr, None)
        if isinstance(v, dict):
            return v
    if isinstance(resp, dict):
        return resp
    return {}

def _find_video_id(obj):
    if isinstance(obj, dict):
        for k in ("videoId", "video_id", "id"):
            v = obj.get(k)
            if isinstance(v, str) and len(v) == 11:
                return v
        for v in obj.values():
            r = _find_video_id(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_video_id(v)
            if r:
                return r
    return None

def _do_job(job):
    out = {"slug": job["slug"], "publish_at": job["publish_at"], "title": job["title"]}
    try:
        mp4 = os.path.join("/home/user", job["video_file"])
        r = subprocess.run(["curl", "-sSL", "--fail", "-o", mp4, job["video_url"]], capture_output=True, text=True)
        if r.returncode != 0:
            out["error"] = "download failed: " + r.stderr[:200]
            return out
        up, up_err = upload_local_file(mp4)
        out["upload"] = {"s3key_present": bool(up.get("s3key")), "err": (up_err or "")[:200]}
        if up_err or not up.get("s3key"):
            out["error"] = "composio upload_local_file failed: " + str(up_err or up)
            return out
        meta = job["metadata"]
        # NOTE: YOUTUBE_UPLOAD_VIDEO is broken upstream (ComposioHQ/composio#2954):
        # it creates the video but never transfers the bytes, so YouTube deletes it
        # with "Can't process file". YOUTUBE_MULTIPART_UPLOAD_VIDEO actually sends the file.
        args = {
            "title": meta["snippet"]["title"],
            "description": meta["snippet"]["description"],
            "tags": meta["snippet"]["tags"],
            "categoryId": 27,
            "privacyStatus": "private",
            "videoFile": {
                "name": job["video_file"],
                "mimetype": "video/mp4",
                "s3key": up["s3key"],
            },
        }
        resp, err = run_composio_tool("YOUTUBE_MULTIPART_UPLOAD_VIDEO", args)
        resp_d = _as_dict(resp)
        out["upload_response"] = resp_d
        if err:
            out["error"] = str(err)
        vid = _find_video_id(resp_d)
        blob = json.dumps(resp_d) + " " + str(err)
        if not vid:
            if any(x in blob for x in ("uploadLimitExceeded", "quotaExceeded", "dailyLimitExceeded")):
                out["limit_reason"] = next((x for x in ("uploadLimitExceeded", "quotaExceeded", "dailyLimitExceeded") if x in blob), "limit")
            else:
                out["error"] = out.get("error") or ("no video id in upload response: " + blob[:300])
            return out
        out["video_id"] = vid

        # Wait for YouTube to actually process the file before scheduling it
        processed = False
        for _ in range(24):
            time.sleep(5)
            lresp, lerr = proxy_execute(
                "GET",
                "https://www.googleapis.com/youtube/v3/videos",
                "YOUTUBE",
                query_params={"part": "status,processingDetails", "id": vid},
            )
            ltxt = str(lresp)
            if "uploadStatus" in ltxt and "'failed'" in ltxt or '"failed"' in ltxt and "uploadStatus" in ltxt:
                out["error"] = "processing failed: " + ltxt[:300]
                break
            if "processingStatus" in ltxt and ("'succeeded'" in ltxt or '"succeeded"' in ltxt):
                processed = True
                break
            if "uploadStatus" in ltxt and ("'processed'" in ltxt or '"processed"' in ltxt):
                processed = True
                break
        out["processed"] = processed
        if not processed:
            out["error"] = out.get("error") or "not processed within 120s"
            return out

        # Schedule: publishAt via YouTube Data API through Composio's proxy
        sched_body = {
            "id": vid,
            "status": {
                "privacyStatus": "private",
                "publishAt": job["publish_at"],
                "selfDeclaredMadeForKids": False,
            },
        }
        sresp, serr = proxy_execute(
            "PUT",
            "https://www.googleapis.com/youtube/v3/videos",
            "YOUTUBE",
            query_params={"part": "status"},
            body=sched_body,
        )
        out["schedule"] = {"ok": not serr, "err": str(serr or "")[:300], "response": sresp}
        if not out["schedule"]["ok"] and "uploadLimitExceeded" in json.dumps(sched_body) + str(serr):
            out["limit_reason"] = "uploadLimitExceeded"

        # Thumbnail: YouTube fetches the host URL directly
        tresp, terr = run_composio_tool(
            "YOUTUBE_UPDATE_THUMBNAIL",
            {"videoId": vid, "thumbnailUrl": job["thumb_url"]},
        )
        out["thumbnail"] = {"ok": not terr, "err": str(terr or "")[:300], "response": _as_dict(tresp)}
    except Exception as e:
        out["error"] = "exception: " + repr(e)[:300]
    return out

results = []
for idx, job in enumerate(JOBS):
    if idx:
        time.sleep(PAUSE_SECONDS)
    out = _do_job(job)
    results.append(out)
    print("PROGRESS=" + json.dumps({k: out.get(k) for k in ("slug", "video_id", "publish_at", "title", "error", "limit_reason") if k in out}), flush=True)
    if out.get("limit_reason"):
        break

print("COMPOSIO_UPLOAD_RESULTS=" + json.dumps(results))

