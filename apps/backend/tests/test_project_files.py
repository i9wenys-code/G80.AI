import hashlib
import io
import json
import zipfile
import pytest
from fastapi.testclient import TestClient
from app.main import app, connect
from app import project_files as pf
from app import visual_assets as va

client=TestClient(app,base_url="http://127.0.0.1:8000")


@pytest.fixture
def project(tmp_path,monkeypatch):
    monkeypatch.setattr(pf,"RELEASE_ROOT",tmp_path/"releases")
    response=client.post("/api/v1/projects",json={"name":"六集文件测试 ../ : 名称"})
    assert response.status_code==200
    return response.json()["id"]


def base(pid):return f"/api/v1/projects/{pid}/files"
def save(pid,n=1,**patch):
    payload={"episode_no":n,"title":f"第{n}集","plot":f"剧情{n}","script":f"人物：第{n}集对白。","asset_refs":[],**patch}
    response=client.put(base(pid)+f"/episodes/{n}",json=payload)
    assert response.status_code==200,response.text
    return response.json()
def publish(pid,v="1.0.0"):
    response=client.post(base(pid)+"/publish",json={"version":v})
    assert response.status_code==200,response.text
    return response.json()
def create_asset(pid,kind="character",**patch):
    response=client.post("/api/v1/visual-assets",json={"scope":"project","project_id":pid,"asset_type":kind,"name":"测试资产","summary":"原始设定",**patch})
    assert response.status_code==200,response.text
    return response.json()["asset"]
def archive(pid,release):
    response=client.get(release["download_url"])
    assert response.status_code==200
    assert hashlib.sha256(response.content).hexdigest()==release["sha256"]
    return zipfile.ZipFile(io.BytesIO(response.content))


def test_split_six_episodes_ignores_appendix_and_requires_confirmation(project):
    source="说明文字\n"+"\n".join(f"## 第{i}集：标题{i}\n正文{i}。" for i in range(1,7))+"\n## 第二部分：制作资料附录\n第7集：不应导入\n附录示例"
    response=client.post(base(project)+"/preview-split",json={"text":source})
    assert response.status_code==200,response.text
    preview=response.json();assert len(preview["items"])==6
    assert preview["appendix_excluded"] and preview["preamble_excluded"]
    assert client.get(base(project)).json()["episodes"]==[]
    body={"items":preview["items"],"destination":"script"}
    assert client.post(base(project)+"/import-split",json=body).status_code==400
    assert client.post(base(project)+"/import-split",json={**body,"confirmed":True}).json()["imported"]==6
    episodes=client.get(base(project)).json()["episodes"]
    assert len(episodes)==6 and episodes[-1]["script"]=="正文6。"


@pytest.mark.parametrize("text",["第一章\n正文\n第二章\n正文","第1集\nA\n第1集\nB","第0集\nA"])
def test_ambiguous_or_duplicate_split_does_not_write(project,text):
    assert client.post(base(project)+"/preview-split",json={"text":text}).status_code==400
    assert not client.get(base(project)).json()["episodes"]


def test_dialogue_mentioning_appendix_is_not_a_document_boundary(project):
    response=client.post(base(project)+"/preview-split",json={"text":"第1集\n甲：请翻到附录。\n第2集\n这里是第二集的剧情。"})
    assert response.status_code==200
    assert len(response.json()["items"])==2
    assert response.json()["appendix_excluded"] is False


def test_import_does_not_silently_overwrite_and_keeps_episode_id(project):
    original=save(project,plot="人工剧情")
    body={"confirmed":True,"destination":"script","items":[{"episode_no":1,"title":"新标题","content":"新对白"}]}
    assert client.post(base(project)+"/import-split",json=body).status_code==409
    assert client.post(base(project)+"/import-split",json={**body,"replace_existing":True}).status_code==200
    updated=client.get(base(project)).json()["episodes"][0]
    assert updated["id"]==original["id"] and updated["plot"]=="人工剧情" and updated["script"]=="新对白"


def test_draft_import_is_project_scoped_and_six_episodes_publish_separately(project):
    draft={"title":"六集剧本","genre":"情感","logline":"故事","characters":[],"source":"template",
           "episodes":[{"title":f"第{i}集","logline":f"剧情{i}","scenes":[f"场次{i}：对白。"]} for i in range(1,7)]}
    draft_id=client.post("/api/v1/story/script/drafts",json={"project_id":project,"draft":draft}).json()["id"]
    other=client.post("/api/v1/projects",json={"name":"另一个项目"}).json()["id"]
    assert client.post(base(other)+"/import-draft",json={"draft_id":draft_id,"confirmed":True}).status_code==404
    assert client.post(base(project)+"/import-draft",json={"draft_id":draft_id}).status_code==400
    assert client.post(base(project)+"/import-draft",json={"draft_id":draft_id,"confirmed":True}).json()["imported"]==6
    release=publish(project)
    with archive(project,release) as z:
        assert z.testzip() is None
        names=z.namelist();assert all(".." not in name.split("/") for name in names)
        md=[n for n in names if "/01_分集剧本/" in n and n.endswith(".md")]
        assert len(md)==6 and all("v1.0.0" in n for n in names)
        manifest=json.loads(z.read(next(n for n in names if n.endswith("版本清单.json"))))
        root=names[0].split("/",1)[0]
        for item in manifest["files"]:
            assert hashlib.sha256(z.read(root+"/"+item["path"])).hexdigest()==item["sha256"]
            assert item["project_version"]=="v1.0.0"
        assert release["manifest"]["episode_numbers"]==[1,2,3,4,5,6]


def test_stable_asset_ids_pinned_revisions_and_immutable_release(project):
    a=create_asset(project)
    register=lambda:client.post(base(project)+"/assets/register",json={"asset_ids":[a["id"]]}).json()["items"][0]["code"]
    assert register()==register()=="CH001"
    save(project,asset_refs=[{"asset_id":a["id"],"version_no":a["version_no"]}])
    first=publish(project)
    original=client.get(first["download_url"]).content
    changed=client.patch(f"/api/v1/visual-assets/{a['id']}",json={"summary":"新设定"}).json()["asset"]
    save(project,script="新对白",asset_refs=[{"asset_id":a["id"],"version_no":changed["version_no"]}])
    second=publish(project,"1.1.0")
    assert client.get(first["download_url"]).content==original
    assert register()=="CH001"
    with archive(project,first) as z:assert "原始设定" in z.read(next(n for n in z.namelist() if n.endswith("CH001_说明_v1.0.0.md"))).decode()
    with archive(project,second) as z:assert "新设定" in z.read(next(n for n in z.namelist() if n.endswith("CH001_说明_v1.1.0.md"))).decode()
    assert client.post(base(project)+"/publish",json={"version":"v1.0.0"}).status_code==409


def test_asset_types_and_cross_project_refs(project):
    codes=[]
    for kind in ("character","scene","prop"):
        a=create_asset(project,kind)
        codes.append(client.post(base(project)+"/assets/register",json={"asset_ids":[a["id"]]}).json()["items"][0]["code"])
    assert codes==["CH001","SC001","PR001"]
    other=client.post("/api/v1/projects",json={"name":"异项目"}).json()["id"]
    foreign=create_asset(other)
    assert client.post(base(project)+"/assets/register",json={"asset_ids":[foreign["id"]]}).status_code==400


def test_document_referenced_asset_cannot_be_physically_removed(project):
    a=create_asset(project)
    save(project,asset_refs=[{"asset_id":a["id"],"version_no":1}])
    assert client.delete(f"/api/v1/visual-assets/{a['id']}?purge=true").status_code==409
    assert client.get(f"/api/v1/visual-assets/{a['id']}").status_code==200


def test_local_cover_and_single_episode_export_from_frozen_snapshot(project):
    va.MEDIA_ROOT.mkdir(parents=True,exist_ok=True)
    image=va.MEDIA_ROOT/"project-file-test.png";image.write_bytes(b'old-png-data')
    a=create_asset(project,cover_url="/media/project-file-test.png")
    save(project,1,asset_refs=[{"asset_id":a["id"],"version_no":a["version_no"]}]);save(project,2)
    release=publish(project)
    image.write_bytes(b'changed-png-data')
    response=client.get(base(project)+f"/releases/{release['id']}/episodes/1/download")
    assert response.status_code==200
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        assert any("第01集_独立剧本_v1.0.0.md" in n for n in z.namelist())
        assert not any("第02集" in n for n in z.namelist())
        assert z.read(next(n for n in z.namelist() if n.endswith('.png')))==b'old-png-data'
    assert client.get(base(project)+f"/releases/{release['id']}/episodes/3/download").status_code==404


def test_publish_rejects_inconsistent_asset_versions_and_invalid_versions(project):
    a=create_asset(project);save(project,1,asset_refs=[{"asset_id":a["id"],"version_no":1}])
    changed=client.patch(f"/api/v1/visual-assets/{a['id']}",json={"summary":"新修订"}).json()["asset"]
    save(project,2,asset_refs=[{"asset_id":a["id"],"version_no":changed["version_no"]}])
    assert client.post(base(project)+"/publish",json={"version":"1.0.0"}).status_code==409
    assert client.post(base(project)+"/publish",json={"version":"../escape"}).status_code==400
    assert client.get(base(project)).json()["releases"]==[]


def test_failed_publication_can_retry_and_cross_project_download_blocked(project,monkeypatch):
    save(project)
    original=pf.render_files
    def fail(*args):raise OSError("simulated disk error")
    with monkeypatch.context() as scoped:
        scoped.setattr(pf,"render_files",fail)
        with pytest.raises(OSError):client.post(base(project)+"/publish",json={"version":"1.0.0"})
    assert client.get(base(project)).json()["releases"]==[]
    result=publish(project)
    other=client.post("/api/v1/projects",json={"name":"另一个下载项目"}).json()["id"]
    assert client.get(base(other)+f"/releases/{result['id']}/download").status_code==404


def test_project_with_versioned_work_cannot_be_accidentally_deleted_or_merged(project):
    save(project)
    other=client.post("/api/v1/projects",json={"name":"目标"}).json()["id"]
    assert client.delete(f"/api/v1/projects/{project}?force=true").status_code==409
    assert client.post("/api/v1/projects/merge",json={"source_ids":[project],"target_id":other}).status_code==409
    assert len(client.get(base(project)).json()["episodes"])==1
