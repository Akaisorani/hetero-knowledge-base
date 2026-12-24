package com.heterokb.mobile;

import android.app.job.*;
import android.content.*;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.net.*;
import android.provider.DocumentsContract;
import java.util.*;
import java.util.concurrent.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import android.database.sqlite.SQLiteStatement;
import org.json.*;
import static java.nio.charset.StandardCharsets.UTF_8;
import static com.heterokb.mobile.Relay.*;

/** A snapshot is uploaded only when rediscovered in the current authorized scan.
 * No queue can send stale rows after a source, folder or identity changes. */
final class PhoneStore extends RecordCipher {
    private static PhoneStore instance;
    static synchronized PhoneStore get(Context c) {
        if(instance==null) instance=new PhoneStore(c.getApplicationContext());
        return instance;
    }

    private final Context context;
    private final Vault settings;
    private final SQLiteDatabase db;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private static final int JOB=807;
    private Mac termKey;
    private int epoch;
    private Scan running;

    private PhoneStore(Context c) {
        super(c,"phone-key");
        context=c;
        settings=new Vault(c,"phone");
        db=c.openOrCreateDatabase("phone.db",0,null);
        db.execSQL("CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,source TEXT,version TEXT,content BLOB,sent INTEGER)");
        db.execSQL("CREATE TABLE IF NOT EXISTS photos(id TEXT PRIMARY KEY,jpeg BLOB)");
        db.execSQL("CREATE TABLE IF NOT EXISTS visual(id TEXT PRIMARY KEY,model TEXT,features BLOB)");
        db.execSQL("CREATE TRIGGER IF NOT EXISTS unvisual AFTER DELETE ON photos BEGIN DELETE FROM visual WHERE id=old.id; END");
        db.execSQL("CREATE TRIGGER IF NOT EXISTS unphoto AFTER DELETE ON records BEGIN DELETE FROM photos WHERE id=old.id; END");
        db.execSQL("CREATE INDEX IF NOT EXISTS bysource ON records(source)");
        db.execSQL("CREATE TABLE IF NOT EXISTS postings(doc INTEGER,term INTEGER,weight INTEGER,PRIMARY KEY(doc,term)) WITHOUT ROWID");
        db.execSQL("CREATE INDEX IF NOT EXISTS lookup ON postings(term,doc)");
        db.execSQL("CREATE TABLE IF NOT EXISTS indexed(doc INTEGER PRIMARY KEY)");
        db.execSQL("CREATE TABLE IF NOT EXISTS previous(oid TEXT PRIMARY KEY,source TEXT)");
        db.execSQL("CREATE TRIGGER IF NOT EXISTS unindex AFTER DELETE ON records BEGIN DELETE FROM postings WHERE doc=old.rowid; DELETE FROM indexed WHERE doc=old.rowid; END");
        db.execSQL("CREATE TABLE IF NOT EXISTS exports(doc TEXT PRIMARY KEY,source TEXT,stamp TEXT)");
    }

    private JobScheduler scheduler() { return context.getSystemService(JobScheduler.class); }

    private void save(JSONObject cfg) throws Exception {
        epoch++;
        boolean active=false;
        for(String s:PhoneSources.NAMES) active|=cfg.optInt(s)>0;
        boolean auto=active && cfg.optBoolean("auto",true);
        settings.save(cfg);
        if(!auto) scheduler().cancel(JOB);
        else if(scheduler().getPendingJob(JOB)!=null) return;
        else if(scheduler().schedule(new JobInfo.Builder(JOB,new ComponentName(context,PhoneJob.class))
                .setPeriodic(3600000L).setRequiresBatteryNotLow(true).setPersisted(true).build())!=JobScheduler.RESULT_SUCCESS)
            throw new Failure("系统未能安排自动同步，请手动同步");
    }

    private void release(Uri uri) {
        try { context.getContentResolver().releasePersistableUriPermission(uri,Intent.FLAG_GRANT_READ_URI_PERMISSION); }
        catch(SecurityException ignored) {}
    }

    synchronized void erase() throws Exception {
        epoch++;
        scheduler().cancel(JOB);
        db.execSQL("DELETE FROM records");
        db.execSQL("DELETE FROM exports");
        db.execSQL("DELETE FROM previous");
        termKey=null;
        eraseKey();
        settings.erase();
        for(UriPermission p:context.getContentResolver().getPersistedUriPermissions())
            if(DocumentsContract.isTreeUri(p.getUri())) release(p.getUri());
    }

    synchronized void folder(int request,Uri uri) throws Exception {
        JSONObject cfg=settings.load();
        String s=PhoneSources.NAMES[request-PhoneSources.TREE];
        if(cfg.optInt(s)!=0 || !DocumentsContract.isTreeUri(uri)) throw new Failure("请先关闭这个来源");
        for(String other:PhoneSources.NAMES)
            if(!s.equals(other) && uri.toString().equals(cfg.optString(other+"Uri")))
                throw new Failure("不同来源请选不同目录");
        context.getContentResolver().takePersistableUriPermission(uri,Intent.FLAG_GRANT_READ_URI_PERMISSION);
        String old=cfg.optString(s+"Uri");
        save(cfg.put(s+"Uri",uri.toString()));
        if(!old.isEmpty() && !old.equals(uri.toString())) release(Uri.parse(old));
    }

    private String personal(Client client) throws Exception {
        JSONObject p=client.run("profile",obj());
        JSONArray libs=p.optJSONArray("libraries");
        if(libs!=null) for(int i=0;i<libs.length();i++) {
            JSONObject lib=libs.getJSONObject(i);
            if(lib.getBoolean("personal") && lib.getBoolean("write"))
                return p.getString("server")+"/"+lib.getString("device");
        }
        return "";
    }

    synchronized JSONObject handle(JSONObject a) throws Exception {
        JSONObject cfg=settings.load();
        String s=a.optString("source");
        boolean valid=Arrays.asList(PhoneSources.NAMES).contains(s);
        switch(a.getString("action")) {
            case "mode":
                int mode=a.getInt("mode");
                if(!valid || mode<0 || mode>2) throw new Failure("请选择来源");
                if(mode>0 && PhoneSources.access(context,cfg,s)==0) throw new Failure("请先授权");
                if(mode==2) {
                    String target=personal(new Client(new Vault(context)));
                    if(target.isEmpty()) throw new Failure("请先加入可写的个人知识库");
                    cfg.put(s+"Account",target);
                } else cfg.remove(s+"Account");
                save(cfg.put(s,mode));
                break;
            case "forget":
                if(!valid || cfg.optInt(s)!=0) throw new Failure("请先关闭来源");
                Object uri=cfg.remove(s+"Uri");
                save(cfg);
                if(uri!=null) release(Uri.parse(uri.toString()));
                break;
            case "options":
                int days=a.getInt("days");
                if(days!=7 && days!=30 && days!=365) throw new Failure("请选择时间范围");
                save(cfg.put("days",days).put("auto",a.getBoolean("auto")).put("wifi",a.getBoolean("wifi")));
                break;
            case "ocr": Models.ocr.download(context,a.optBoolean("stop")); break;
            case "scan": start(null); break;
            case "stop": epoch++; break;
            case "clear":
                if(!valid && !s.equals("shared") && !s.equals("snap")) throw new Failure("请选择来源");
                epoch++;
                db.delete("exports","source=?",new String[]{s});
                db.delete("records","source=?",new String[]{s});
                db.delete("previous","source=?",new String[]{s});
                break;
            case "deletePhoto":
                db.delete("records","source='snap' AND id=?",new String[]{a.getString("id")});
                return obj();
            case "local":
                String body=a.getString("text").trim();
                if(body.isEmpty() || body.length()>16000) throw new Failure("请填写 1 至 16000 字");
                String title=a.optString("title").trim();
                String id=UUID.randomUUID().toString();
                put(cfg,id,"shared","",obj("title",title.isEmpty()?body.substring(0,Math.min(35,body.length())):title,"text",body));
                break;
            case "recall": return recall(a,cfg);
            case "versions": return versions(a);
            case "original":
                try(Cursor c=db.rawQuery("SELECT content FROM records WHERE id=? AND version=?",new String[]{a.getString("id"),a.getString("version")})){
                    if(!c.moveToFirst()) throw new Failure("本机资料已更新或清除，请重新检索");
                    return open(a.getString("id"),c.getBlob(0));
                }
            case "search": return search(a);
            case "status": break;
            default: throw new Failure("未知操作");
        }
        JSONObject modes=obj(),access=obj(),folders=obj(),counts=obj(),sent=obj();
        for(String name:PhoneSources.NAMES) {
            modes.put(name,cfg.optInt(name));
            access.put(name,PhoneSources.access(context,cfg,name));
            if(cfg.has(name+"Uri")) folders.put(name,DocumentsContract.getTreeDocumentId(Uri.parse(cfg.getString(name+"Uri"))));
        }
        try(Cursor c=db.rawQuery("SELECT source,count(*),sum(sent) FROM records GROUP BY source",null)) {
            while(c.moveToNext()) {
                counts.put(c.getString(0),c.getInt(1));
                sent.put(c.getString(0),c.getInt(2));
            }
        }
        return obj("modes",modes,"access",access,"folders",folders,"counts",counts,"sent",sent,
            "days",cfg.optInt("days",30),"auto",cfg.optBoolean("auto",true),"wifi",cfg.optBoolean("wifi",true),
            "ocr",Models.ocr.status(context),"active",running!=null,
            "message",running==null?cfg.optString("last"):running.status(),"time",cfg.optLong("time"));
    }

    // Separate encrypted blob, never selected for indexing, chat history or upload.
    synchronized void savePhoto(String id,byte[] jpeg,JSONObject a) throws Exception {
        String title=a.getString("title").trim(), text=a.getString("text").trim();
        if(title.isEmpty() || title.length()>200 || text.isEmpty() || text.length()>16000)
            throw new Failure("标题最多 200 字，正文最多 16000 字");
        db.beginTransaction();
        try {
            db.execSQL("INSERT INTO records VALUES(?, 'snap', ?, ?, 0)",
                new Object[]{id,id,seal(id,obj("title",title,"text",text))});
            db.execSQL("INSERT INTO photos VALUES(?,?)",new Object[]{id,sealBytes("jpeg/"+id,jpeg)});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    synchronized byte[] photo(String id) throws Exception {
        try(Cursor c=db.rawQuery("SELECT jpeg FROM photos WHERE id=?",new String[]{id})) {
            if(!c.moveToFirst()) throw new Failure("照片已清除");
            return openBytes("jpeg/"+id,c.getBlob(0));
        }
    }

    synchronized List<String> missingImages() {
        List<String> ids=new ArrayList<>();
        try(Cursor c=db.rawQuery("SELECT p.id FROM photos p LEFT JOIN visual v ON p.id=v.id AND v.model=? WHERE v.id IS NULL",
                new String[]{ImageFeatures.VERSION})) {
            while(c.moveToNext()) ids.add(c.getString(0));
        }
        return ids;
    }
    private static String visualKey(String id) { return "visual/"+ImageFeatures.VERSION+"/"+id; }

    synchronized void indexImage(String id,ImageFeatures image) throws Exception {
        // Inference runs outside the lock. A concurrent erase/delete must win.
        try(Cursor c=db.rawQuery("SELECT 1 FROM photos WHERE id=?",new String[]{id})) {
            if(!c.moveToFirst()) return;
        }
        db.execSQL("INSERT OR REPLACE INTO visual VALUES(?,?,?)",
            new Object[]{id,ImageFeatures.VERSION,sealBytes(visualKey(id),image.bytes)});
    }

    private static final class Match {
        final String id;
        final float score;
        Match(String id,float score) { this.id=id; this.score=score; }
    }

    JSONObject similarImages(ImageFeatures query,java.util.function.BooleanSupplier active) throws Exception {
        PriorityQueue<Match> best=new PriorityQueue<>(Comparator.comparingDouble(m->m.score));
        long after=0;
        int searched=0;
        // Release the store between batches. Never read JPEGs or notes to rank matches.
        while(active.getAsBoolean()) {
            Map<String,byte[]> batch=new LinkedHashMap<>();
            synchronized(this) {
                try(Cursor c=db.rawQuery("SELECT rowid,id,features FROM visual WHERE model=? AND rowid>? ORDER BY rowid LIMIT 48",
                        new String[]{ImageFeatures.VERSION,Long.toString(after)})) {
                    while(c.moveToNext()) {
                        after=c.getLong(0);
                        String id=c.getString(1);
                        batch.put(id,openBytes(visualKey(id),c.getBlob(2)));
                    }
                }
            }
            if(batch.isEmpty()) break;
            for(Map.Entry<String,byte[]> row:batch.entrySet()) {
                float score=query.similarity(new ImageFeatures(row.getValue()));
                searched++;
                if(score<ImageFeatures.MIN_SCORE) continue;
                best.add(new Match(row.getKey(),score));
                if(best.size()>12) best.poll();
            }
        }
        List<Match> matches=new ArrayList<>(best);
        matches.sort((a,b)->Float.compare(b.score,a.score));
        JSONArray items=new JSONArray();
        synchronized(this) {
            for(Match m:matches) {
                try(Cursor c=db.rawQuery("SELECT content,sent FROM records WHERE source='snap' AND id=?",new String[]{m.id})) {
                    if(!c.moveToFirst()) continue;
                    JSONObject note=open(m.id,c.getBlob(0));
                    items.put(note.put("id",m.id).put("sent",c.getInt(1)==1));
                }
            }
        }
        return obj("items",items,"searched",searched);
    }

    void uploadPhotoText(Client client,String id) throws Exception {
        JSONObject payload;
        synchronized(this) {
            try(Cursor c=db.rawQuery("SELECT content FROM records WHERE source='snap' AND id=?",new String[]{id})) {
                if(!c.moveToFirst()) throw new Failure("照片已清除");
                payload=open(id,c.getBlob(0));
            }
        }
        MeetingStore.writeVerified(client,payload.put("id",id));
        synchronized(this) {
            db.execSQL("UPDATE records SET sent=1 WHERE source='snap' AND id=?",new Object[]{id});
        }
    }

    private JSONObject search(JSONObject a) throws Exception {
        String s=a.optString("source"), q=a.optString("query").trim().toLowerCase(Locale.ROOT);
        JSONArray list=new JSONArray();
        long before=a.optLong("before",Long.MAX_VALUE), next=0;
        try(Cursor c=db.rawQuery("SELECT rowid,id,source,content,sent FROM records WHERE rowid<?"+
            (s.isEmpty()?"":" AND source=?")+" ORDER BY rowid DESC",
            s.isEmpty()?new String[]{""+before}:new String[]{""+before,s})) {
            while(c.moveToNext()) {
                JSONObject item=open(c.getString(1),c.getBlob(3));
                String title=item.getString("title"),text=item.getString("text");
                if(!(title+"\n"+text).toLowerCase(Locale.ROOT).contains(q)) continue;
                if(c.getString(2).equals("snap")) item.put("id",c.getString(1));
                list.put(item.put("source",c.getString(2)).put("sent",c.getInt(4)>0));
                if(list.length()==20) { next=c.getLong(0); break; }
            }
        }
        return obj("items",list,"next",next);
    }

    private static String hash(JSONObject cfg,String value){
        return UUID.nameUUIDFromBytes((cfg.optString("seed")+"\n"+value).getBytes(UTF_8)).toString();
    }
    private String copyId(JSONObject cfg,String version,JSONObject item) throws Exception {
        return "memory:"+hash(cfg,version+"\n"+item.getString("text"));
    }
    // Track only snapshots whose exact upload identity was confirmed on this device.
    private void retire(JSONObject cfg,String id) throws Exception {
        try(Cursor c=db.rawQuery("SELECT source,version,content FROM records WHERE id=? AND sent=1",new String[]{id})){
            if(c.moveToFirst()) db.execSQL("INSERT OR REPLACE INTO previous VALUES(?,?)",
                new Object[]{copyId(cfg,c.getString(1),open(id,c.getBlob(2))),c.getString(0)});
        }
        db.delete("records","id=?",new String[]{id});
    }
    private JSONObject versions(JSONObject a) throws Exception {
        JSONArray ids=a.getJSONArray("ids"),older=new JSONArray();
        for(int i=0;i<ids.length();i++){
            String oid=ids.getString(i);
            try(Cursor c=db.rawQuery("SELECT 1 FROM previous WHERE oid=?",new String[]{oid})){
                if(c.moveToFirst()) older.put(oid);
            }
        }
        return obj("older",older);
    }
    private void put(JSONObject cfg,String id,String s,String version,JSONObject item) throws Exception {
        byte[] payload=seal(id,item);
        db.beginTransaction();
        try {
            retire(cfg,id);
            db.execSQL("INSERT INTO records VALUES(?,?,?,?,0)",new Object[]{id,s,version,payload});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    private long token(String t) {
        return java.nio.ByteBuffer.wrap(termKey.doFinal(t.getBytes(UTF_8))).getLong();
    }
    // Lazy migration also covers pre-0.7.4 encrypted rows. Keep plaintext out of SQLite.
    private void index(JSONObject cfg) throws Exception {
        if(termKey==null) {
            if(!cfg.has("indexKey")) settings.save(cfg.put("indexKey",UUID.randomUUID().toString()));
            termKey=Mac.getInstance("HmacSHA256");
            termKey.init(new SecretKeySpec(cfg.getString("indexKey").getBytes(UTF_8),"HmacSHA256"));
        }
        db.beginTransaction();
        try(Cursor c=db.rawQuery("SELECT rowid,id,content,source FROM records WHERE rowid NOT IN (SELECT doc FROM indexed)",null);
            SQLiteStatement post=db.compileStatement("INSERT OR REPLACE INTO postings VALUES(?,?,?)")){
            while(c.moveToNext()) {
                JSONObject item=open(c.getString(1),c.getBlob(2));
                Set<String> title=LocalTerms.tokens(item.getString("title"),false);
                Set<String> terms=LocalTerms.tokens(item.getString("text"),false);
                if("snap".equals(c.getString(3))) {
                    String text=item.getString("text");
                    for(int i=0;i<text.length();i++)
                        if(Character.UnicodeScript.of(text.charAt(i))==Character.UnicodeScript.HAN)
                            terms.add(text.substring(i,i+1));
                }
                terms.addAll(title);
                post.bindLong(1,c.getLong(0));
                for(String term:terms){
                    post.bindLong(2,token(term));
                    post.bindLong(3,title.contains(term)?2:1);
                    post.executeInsert();
                }
                db.execSQL("INSERT INTO indexed VALUES(?)",new Object[]{c.getLong(0)});
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }
    private JSONObject recall(JSONObject a,JSONObject cfg) throws Exception {
        String query=a.getString("query");
        Set<String> terms=LocalTerms.tokens(query,true);
        JSONArray hits=new JSONArray();
        if(terms.isEmpty()) return obj("items",hits);
        index(cfg);
        List<String> keys=new ArrayList<>();
        for(String t:terms){keys.add(""+token(t));if(keys.size()==64) break;}
        String sql="SELECT r.id,r.source,r.version,r.content,r.sent FROM (SELECT doc,sum(weight) AS score,count(*) AS coverage "+
            "FROM postings WHERE term IN ("+String.join(",",Collections.nCopies(keys.size(),"?"))+
            ") GROUP BY doc ORDER BY coverage DESC, score DESC,doc DESC LIMIT 8) p JOIN records r ON r.rowid=p.doc "+
            "ORDER BY p.coverage DESC,p.score DESC,p.doc DESC";
        try(Cursor c=db.rawQuery(sql,keys.toArray(new String[0]))){
            while(c.moveToNext()){
                String id=c.getString(0),version=c.getString(2);
                JSONObject item=open(id,c.getBlob(3));
                String text=item.getString("text"), folded=LocalTerms.fold(text);
                int start=0;
                for(String t:terms) {
                    int pos=folded.indexOf(t);
                    if(pos>=0){start=Math.min(text.length(),Math.max(0,pos-55));break;}
                }
                int end=Math.min(text.length(),start+240);
                if(start>0 && start<text.length() && Character.isLowSurrogate(text.charAt(start))) start--;
                if(end<text.length() && Character.isLowSurrogate(text.charAt(end))) end--;
                hits.put(obj("id",id,"source",c.getString(1),"version",version,"title",item.getString("title"),
                    "excerpt",(start>0?"…":"")+text.substring(start,end)+(end<text.length()?"…":""),
                    "copy",c.getInt(4)==1?(c.getString(1).equals("snap")?"memory:"+id:copyId(cfg,version,item)):null));
            }
        }
        return obj("items",hits);
    }

    synchronized boolean start(Runnable finished) throws Exception {
        JSONObject cfg=settings.load();
        if(running!=null || (finished!=null && !cfg.optBoolean("auto",true))) return false;
        if(!cfg.has("seed")) settings.save(cfg.put("seed",UUID.randomUUID().toString()));
        Scan scan=new Scan(cfg,epoch,finished);
        running=scan;
        worker.execute(scan);
        return true;
    }
    synchronized void stopped(Runnable task) {
        if(running!=null && running.finished==task) epoch++;
    }

    interface Text { String read() throws Exception; }
    final class Scan implements Runnable {
        final JSONObject cfg;
        final Runnable finished;
        final int generation;
        final Client client=new Client(new Vault(context));
        final Set<String> warnings=new LinkedHashSet<>();
        volatile int added,uploaded,skipped;
        int media, attempts;
        boolean offline;
        boolean complete;
        // Skip unchanged exports only for scheduled runs. Manual refresh also checks
        // providers whose timestamps are coarse. Never cache an unverified upload.
        boolean cached(String doc,String stamp) {
            complete=true;
            if(finished==null || stamp.isEmpty()) return false;
            synchronized(PhoneStore.this) {
                try(Cursor c=db.rawQuery("SELECT 1 FROM exports WHERE doc=? AND stamp=?",new String[]{doc,stamp})) {
                    return c.moveToFirst();
                }
            }
        }
        void remember(String doc,String source,String stamp) {
            synchronized(PhoneStore.this) {
                check();
                if(complete && !stamp.isEmpty())
                    db.execSQL("INSERT OR REPLACE INTO exports VALUES(?,?,?)",new Object[]{doc,source,stamp});
                else db.delete("exports","doc=?",new String[]{doc});
            }
        }
        String account;
        Scan(JSONObject cfg,int generation,Runnable finished) {
            this.cfg=cfg; this.generation=generation; this.finished=finished;
        }
        String status() { return "新增或更新 "+added+" · 已上传 "+uploaded+(skipped>0?" · 跳过 "+skipped:""); }
        void check() {
            synchronized(PhoneStore.this) {
                if(epoch!=generation) throw new CancellationException();
            }
        }
        String hash(String value) {
            return PhoneStore.hash(cfg,value);
        }
        void cancelEvent(String key) throws Exception {
            String id=hash("calendar\n"+key);
            JSONObject prior;
            synchronized(PhoneStore.this){
                check();
                try(Cursor c=db.rawQuery("SELECT content FROM records WHERE id=?",new String[]{id})){
                    if(!c.moveToFirst()) return;
                    prior=open(id,c.getBlob(0));
                }
            }
            String title=prior.getString("title"),text=prior.getString("text");
            if(!title.startsWith("日程 · 已取消 · ")){
                title="日程 · 已取消 · "+title.substring("日程 · ".length());
                text="已取消。以下仅为原安排：\n"+text;
            }
            add("calendar",key,title,text);
        }
        void adoptCalendarKey(String oldKey,String newKey) throws Exception {
            synchronized(PhoneStore.this) {
                check();
                String oldId=hash("calendar\n"+oldKey),id=hash("calendar\n"+newKey);
                try(Cursor c=db.rawQuery("SELECT content,sent,version FROM records WHERE id=? AND NOT EXISTS(SELECT 1 FROM records WHERE id=?)",
                        new String[]{oldId,id})){
                    if(!c.moveToFirst()) return;
                    JSONObject row=open(oldId,c.getBlob(0));
                    // Retain the original upload ID until the content actually changes.
                    db.execSQL("UPDATE records SET id=?,content=? WHERE id=?",new Object[]{id,seal(id,row),oldId});
                }
            }
        }
        void add(String source,String key,String title,String text) throws Exception {
            add(source,key,title,title+"\n"+text,()->text,false);
        }
        void add(String s,String key,String title,String stamp,Text extract,boolean expensive) throws Exception {
            check();
            String id=hash(s+"\n"+key),version=hash(id+"\n"+stamp);
            JSONObject item=null;
            boolean cloud=cfg.optInt(s)==2;
            synchronized(PhoneStore.this) {
                check();
                try(Cursor c=db.rawQuery("SELECT content,sent FROM records WHERE id=? AND version=?",new String[]{id,version})) {
                    if(c.moveToFirst()) {
                        if(!cloud || c.getInt(1)!=0) return;
                        if(offline || attempts>=40) {
                            if(!offline) warnings.add("上传分批继续");
                            complete=false;
                            return;
                        }
                        item=open(id,c.getBlob(0));
                    }
                }
            }
            if(item==null) {
                if(expensive && media++>=20) { warnings.add("图文识别分批继续"); return; }
                String text=extract.read();
                if(text.isEmpty()) return;
                item=obj("title",title.substring(0,Math.min(title.length(),200)),"text",text.substring(0,Math.min(text.length(),16000)));
                synchronized(PhoneStore.this) {
                    check();
                    if(s.equals("calendar")){
                        try(Cursor c=db.rawQuery("SELECT content FROM records WHERE id=? AND sent=1", new String[]{id})){
                            if(c.moveToFirst()){
                                JSONObject saved=open(id,c.getBlob(0));
                                if(saved.getString("text").equals(item.getString("text")) &&
                                    saved.getString("title").equals(item.getString("title"))) return;
                            }
                        }
                    }
                    put(cfg,id,s,version,item);
                    added++;
                }
            }
            if(!cloud) return;
            boolean preceding=complete;
            complete=false;
            if(offline) return;
            if(attempts>=40) { warnings.add("上传分批继续"); return; }
            if(cfg.optBoolean("wifi",true) && context.getSystemService(ConnectivityManager.class).isActiveNetworkMetered()) {
                offline=true; warnings.add("等待非计费网络"); return;
            }
            if(account==null) account=personal(client);
            if(account.isEmpty() || !account.equals(cfg.optString(s+"Account"))) { warnings.add("请重新确认个人库"); return; }
            if(PhoneSources.access(context,cfg,s)==0) throw new SecurityException();
            check();
            attempts++;
            try { MeetingStore.writeVerified(client,item.put("id",hash(version+"\n"+item.getString("text")))); }
            catch(Exception e) { offline=true; warnings.add("上传未确认，下次重试"); return; }
            synchronized(PhoneStore.this) {
                db.delete("previous","oid=?",new String[]{"memory:"+item.getString("id")});
                db.execSQL("UPDATE records SET sent=1 WHERE id=? AND version=?",new Object[]{id,version});
                uploaded++;
                complete=preceding;
            }
        }

        public void run() {
            android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_BACKGROUND);
            try(PhoneSources reader=new PhoneSources(context,this)) {
                for(String s:PhoneSources.NAMES) if(cfg.optInt(s)>0) {
                    check();
                    try {
                        if(PhoneSources.access(context,cfg,s)==0) throw new SecurityException();
                        reader.read(s);
                    } catch(CancellationException e) { throw e; }
                    catch(SecurityException e) { warnings.add(PhoneSources.label(s)+"需授权"); }
                    catch(Exception e) { warnings.add(PhoneSources.label(s)+"读取失败"); }
                }
            } catch(CancellationException ignored) {}
            finally {
                synchronized(PhoneStore.this) {
                    running=null;
                    try {
                        String result=status()+(generation!=epoch?" · 已停止":"");
                        if(!warnings.isEmpty()) result+=" · "+String.join("，",warnings);
                        JSONObject latest=settings.load();
                        if(latest.has("seed")) settings.save(latest.put("last",result).put("time",System.currentTimeMillis()));
                    } catch(Exception ignored) {}
                }
                if(finished!=null) finished.run();
            }
        }
    }
}
