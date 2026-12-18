"""Publish, back up and restore on the same single-writer worker as downloads."""
from __future__ import annotations

import os
from concurrent.futures import CancelledError
from pathlib import Path

import tomato
from . import backups, preferences
from .reader_store import ReaderStore


def _publish(home, data, events):
    from .exports import generate
    book = data["book"]
    entry = next((b for b in ReaderStore(home).books() if b["id"] == book), None)
    if not entry:
        raise ValueError("这本书不在书架上")
    events.begin_book(book, entry["title"])
    formats = data["formats"]
    if (not isinstance(formats,list) or not formats or
            not all(f in ("txt","epub","pdf","chapters","wav","mp3") for f in formats)
            or len(set(formats)) != len(formats)):
        raise ValueError("请选择导出格式")
    if "mp3" in formats and data.get("onlineConfirmed") is not True:
        raise ValueError("生成 MP3 前，请先确认发送给在线语音服务的章节")
    title = data["name"]
    if not isinstance(title,str) or not 1 <= len(title.strip()) <= 120:
        raise ValueError("请输入有效的导出书名")
    prefs = preferences.load(home)
    first, last = data.get("start",1), data.get("end",entry["total"])
    if type(first) is not int or type(last) is not int or not 1<=first<=last<=entry["total"]:
        raise ValueError("请选择有效的章节范围")
    voice = data.get("voice","")
    if not isinstance(voice,str) or len(voice)>250:
        raise ValueError("请选择语音")
    for key in ("rate","volume"):
        value = data.get(key, prefs[key])
        if not preferences._validate(key,value):
            raise ValueError("请检查语速和音量")
        prefs[key] = value
    folder = preferences.destination(home)
    folder.mkdir(parents=True, exist_ok=True)
    paths = generate(home, book, folder, title.strip(), formats, events, start=first, end=last,
                     voice=voice, rate=prefs["rate"], volume=prefs["volume"],
                     comments=data.get("comments") is True, comment_limit=prefs["commentLimit"],
                     pictures=data.get("pictures") is not False)
    events.output_dir = folder
    after = data.get("after", prefs["after"])
    message = "已导出 " + "、".join("分章 TXT" if f=="chapters" else f.upper() for f in formats)
    if after in ("file","folder"):
        target = Path(paths[0]) if after=="file" and len(paths)==1 else folder
        if target.is_dir() or target.suffix.lower() in (".txt",".pdf",".epub",".wav",".mp3"):
            try:
                os.startfile(str(target))
            except (AttributeError,OSError):
                message += "，可在文件夹中查看"
    return dict(book=book,title=entry["title"],state="done",message=message)


def execute_tool(args, events):
    home, data = args.home, args.payload
    try:
        with tomato.exclusive(home):
            if args.action == "publish":
                row = _publish(home,data,events)
            elif args.action == "backup":
                events.begin_book("", "备份书库")
                path = backups.backup(home, data["destination"], events)
                events.output_dir = path.parent
                row = dict(book="",title="书库备份",state="done",message="备份已保存")
            else:
                events.begin_book("", "校验并恢复书库")
                with events.restore_guard():
                    events.output_dir = backups.restore(home, data["source"], data["token"], events)
                row = dict(book="",title="书库已恢复",state="done",message="已保留恢复前的书库")
            events.finish_book(row)
    except CancelledError:
        raise
    except ValueError:
        raise
    except (KeyError,TypeError) as exc:
        raise ValueError("请检查任务选项") from exc
    except OSError as exc:
        raise ValueError("无法读写文件，请检查磁盘空间和文件夹权限") from exc
