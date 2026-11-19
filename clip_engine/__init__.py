from importlib import import_module
_aliases={"discover":"sources.discover","ingest":"sources.ingest","live":"sources.live","transcribe":"pick.transcribe","llm":"pick.llm","rank":"pick.rank","edit":"edit.edit","captions":"edit.captions","facecam":"edit.facecam","music":"edit.music","masks":"safety.masks","nsfw":"safety.nsfw","qa":"safety.qa","assign":"publish.assign","queue":"publish.queue","veto":"publish.veto","post_discord":"publish.post_discord","watchdog":"ops.watchdog","run":"ops.run","clean":"edit.clean","detect":"sources.detect","discord_post":"publish.discord_post"}
for _name,_path in _aliases.items():
 try: globals()[_name]=import_module("."+_path,__name__)
 except ImportError: pass
