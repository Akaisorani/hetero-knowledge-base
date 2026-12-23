package com.heterokb.mobile;

import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import java.util.*;
import java.util.regex.Pattern;
import org.json.*;
import static com.heterokb.mobile.Relay.*;

/** Only timing, counters and opaque IDs in plaintext. All content uses a
 * local data key wrapped by a separate Keystore vault. */
final class MeetingStore extends RecordCipher {
    private static MeetingStore instance;
    private final SQLiteDatabase db;

    static synchronized MeetingStore get(Context c) {
        if(instance==null) instance=new MeetingStore(c.getApplicationContext());
        return instance;
    }

    private MeetingStore(Context c) {
        super(c,"meetings");
        db=c.openOrCreateDatabase("sessions.db",0,null);
        db.execSQL("CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, created INTEGER, live INTEGER, status TEXT, elapsed INTEGER, checks INTEGER, dropped INTEGER, duration INTEGER, wall INTEGER, names BLOB)");
        db.execSQL("CREATE TABLE IF NOT EXISTS capture_summary(session TEXT PRIMARY KEY, counters BLOB)");
        db.execSQL("CREATE TABLE IF NOT EXISTS chapters(id TEXT PRIMARY KEY, session TEXT, lo INTEGER, hi INTEGER, payload BLOB)");
        db.execSQL("CREATE TABLE IF NOT EXISTS lines(id TEXT PRIMARY KEY, session TEXT, pos INTEGER, start INTEGER, end INTEGER, voice INTEGER, content BLOB, state TEXT, UNIQUE(session,pos))");
    }

    synchronized void captureSummary(String id,JSONObject value) throws Exception {
        db.execSQL("INSERT OR REPLACE INTO capture_summary VALUES(?,?)",new Object[]{id,seal(id,value)});
    }

    synchronized void begin(String id,boolean live) throws Exception {
        db.execSQL("INSERT INTO sessions VALUES(?,?,?,'running',0,0,0,0,0,?)",
            new Object[]{id,System.currentTimeMillis(),live?1:0,seal(id,obj())});
    }

    synchronized long[] resume(String id,LiveInput input) throws Exception {
        try(Cursor c=db.rawQuery("SELECT elapsed,checks,dropped,wall,(SELECT coalesce(max(pos),0) FROM lines WHERE session=s.id),(SELECT coalesce(max(end),0) FROM lines WHERE session=s.id) FROM sessions s WHERE id=? AND live=1",new String[]{id})) {
            if(!c.moveToFirst()) throw new Failure("采集记录不存在");
            try(Cursor saved=db.rawQuery("SELECT counters FROM capture_summary WHERE session=?",new String[]{id})) {
                if(saved.moveToFirst()) input.restore(open(id,saved.getBlob(0)));
            }
            db.execSQL("UPDATE sessions SET status='running' WHERE id=?",new Object[]{id});
            return new long[]{Math.max(c.getLong(0),c.getLong(5)),c.getLong(1),c.getLong(2),c.getLong(3),c.getLong(4)};
        }
    }

    synchronized void progress(String id,String status,long elapsed,long checks,int dropped,long duration,long wall) {
        db.execSQL("UPDATE sessions SET status=?,elapsed=?,checks=?,dropped=?,duration=?,wall=? WHERE id=?",
            new Object[]{status,elapsed,checks,dropped,duration,wall,id});
    }

    private static final Pattern MEMORY=Pattern.compile("记住|记得|提醒|我喜欢|我习惯|我偏好|我的目标|别忘|明天|下周|待办|remember|remind|i prefer|i like|tomorrow|next week|忘れず|覚えて|기억|내일",Pattern.CASE_INSENSITIVE);
    private static final Pattern KNOWLEDGE=Pattern.compile("决定|决议|结论|方案|截止|负责|确认|安排|约定|计划|需要|定义|关键|预算|deadline|decided|decision|agreed|action item|responsible|we will|決定|予定|결정|계획",Pattern.CASE_INSENSITIVE);
    private static final Pattern PRIVATE=Pattern.compile("密码|密钥|私钥|验证码|身份证|银行卡|password|secret|token|api.key|[0-9０-９]{7,}|@",Pattern.CASE_INSENSITIVE);

    static String category(String text) {
        if(text.length()<5 || PRIVATE.matcher(text).find()) return "";
        if(KNOWLEDGE.matcher(text).find()) return "知识";
        if(MEMORY.matcher(text).find()) return "记忆";
        return "";
    }

    static String highlight(String text,boolean compact) {
        if(PRIVATE.matcher(text).find()) return "";
        String strict=category(text);
        return strict.isEmpty()?Highlights.tag(text,compact):strict;
    }

    synchronized String append(String session,int index,long start,long end,int speaker,String lang,String text,boolean auto,JSONObject info) throws Exception {
        String id=UUID.randomUUID().toString();
        String kind=info.optString("highlight",category(text));
        String state=auto && !category(text).isEmpty() && !kind.isEmpty()?"pending":"local";
        byte[] data=seal(id,new JSONObject(info.toString()).put("text",text).put("lang",lang).put("kind",kind));
        db.execSQL("INSERT INTO lines VALUES(?,?,?,?,?,?,?,?)",new Object[]{id,session,index,start,end,speaker,data,state});
        return state.equals("pending")?id:null;
    }

    synchronized void candidate(String session,int first,int last,JSONObject data) throws Exception {
        try(Cursor c=db.rawQuery("SELECT id,content FROM lines WHERE session=? AND pos BETWEEN ? AND ?",
                new String[]{session,String.valueOf(first),String.valueOf(last)})) {
            while(c.moveToNext()) {
                String id=c.getString(0);
                JSONObject value=open(id,c.getBlob(1)).put("heard",data.getString("heard"))
                    .put("revision",data.optString("revision")).put("gpu",data.optBoolean("gpu"));
                db.execSQL("UPDATE lines SET content=? WHERE id=?",new Object[]{seal(id,value),id});
            }
        }
    }

    synchronized void regroup(String session,int[] mapping) throws Exception {
        try(Cursor c=db.rawQuery("SELECT names FROM sessions WHERE id=?",new String[]{session})) {
            if(!c.moveToFirst() || open(session,c.getBlob(0)).length()>0) return;
        }
        db.beginTransaction();
        try {
            for(int i=1;i<mapping.length;i++) if(mapping[i]!=i)
                db.execSQL("UPDATE lines SET voice=? WHERE session=? AND voice=? AND state='local'",
                    new Object[]{mapping[i],session,i});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    synchronized void saved(String id) {
        db.execSQL("UPDATE lines SET state='saved' WHERE id=?",new Object[]{id});
    }

    // The encrypted snapshot makes retries independent of later speaker renames.
    private synchronized JSONObject prepareChapter(String session,int first,int last,String title) throws Exception {
        if(session.equals(MeetingService.current) || first<1 || last<first || last-first>=100)
            throw new Failure("请刷新会议记录");
        String[] range={session,String.valueOf(first),String.valueOf(last)};
        JSONObject names;
        try(Cursor c=db.rawQuery("SELECT names FROM sessions WHERE id=?",new String[]{session})) {
            if(!c.moveToFirst()) throw new Failure("记录不存在");
            names=open(session,c.getBlob(0));
        }
        StringBuilder body=new StringBuilder();
        String id=UUID.randomUUID().toString();
        try(Cursor c=db.rawQuery("SELECT id,start,voice,content FROM lines WHERE session=? AND pos BETWEEN ? AND ? AND state='local' ORDER BY pos",range)) {
            if(c.getCount()!=last-first+1) throw new Failure("记录已变化，请刷新后重试");
            while(c.moveToNext()) {
                String name=names.optString(c.getString(2),"");
                if(name.isEmpty()) name=c.getInt(2)==0?"未分配":"讲话人 "+c.getInt(2);
                long sec=c.getLong(1)/1000;
                if(body.length()>0) body.append('\n');
                body.append(String.format(Locale.ROOT,"[%02d:%02d:%02d] %s  ",sec/3600,sec/60%60,sec%60,name));
                body.append(open(c.getString(0),c.getBlob(3)).getString("text"));
            }
        }
        if(body.length()>16000 || title.length()>100) throw new Failure("章节过长，请分段写入");
        JSONObject payload=obj("id",id,"text",body.toString(),"title","知识 · "+title);
        db.beginTransaction();
        try {
            db.execSQL("INSERT INTO chapters VALUES(?,?,?,?,?)",new Object[]{id,session,first,last,seal(id,payload)});
            db.execSQL("UPDATE lines SET state='chapter' WHERE session=? AND pos BETWEEN ? AND ?",range);
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        return payload;
    }

    void chapter(Client client,JSONObject args) throws Exception {
        String session=args.getString("session");
        JSONObject payload;
        if(args.has("retry")) {
            String id=args.getString("retry");
            synchronized(this) {
                try(Cursor c=db.rawQuery("SELECT payload FROM chapters WHERE id=? AND session=?",new String[]{id,session})) {
                    if(!c.moveToFirst()) throw new Failure("章节已处理，请刷新");
                    payload=open(id,c.getBlob(0));
                }
            }
        } else {
            payload=prepareChapter(session,args.getInt("first"),args.getInt("last"),args.getString("title"));
        }
        writeVerified(client,payload);
        synchronized(this) {
            db.beginTransaction();
            try {
                String id=payload.getString("id");
                db.execSQL("UPDATE lines SET state='saved' WHERE session=? AND pos BETWEEN (SELECT lo FROM chapters WHERE id=?) AND (SELECT hi FROM chapters WHERE id=?)",
                    new Object[]{session,id,id});
                db.delete("chapters","id=?",new String[]{id});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
        }
    }

    // Never hold the database monitor across the network.
    void upload(Client client,String line,String manualKind) throws Exception {
        JSONObject payload;
        synchronized(this) {
            try(Cursor c=db.rawQuery("SELECT content,state FROM lines WHERE id=?",new String[]{line})) {
                if(!c.moveToFirst()) throw new Failure("片段不存在");
                if(c.getString(1).equals("saved")) return;
                if(c.getString(1).equals("chapter")) throw new Failure("请按章节重试");
                JSONObject value=open(line,c.getBlob(0));
                String kind=value.optString("uploadKind",value.getString("kind"));
                if(c.getString(1).equals("local")) {
                    if(!"知识".equals(manualKind) && !"记忆".equals(manualKind)) throw new Failure("请选择类别");
                    kind=manualKind;
                    value.put("uploadKind",kind);
                    db.execSQL("UPDATE lines SET content=?,state='pending' WHERE id=?",new Object[]{seal(line,value),line});
                }
                String text=value.getString("text");
                payload=obj("text",text,"id",line,"title",kind+" · "+text.substring(0,text.offsetByCodePoints(0,Math.min(42,text.codePointCount(0,text.length())))));
            }
        }
        writeVerified(client,payload);
        saved(line);
    }

    static void writeVerified(Client client,JSONObject payload) throws Exception {
        JSONArray libs=client.run("profile",obj()).getJSONArray("libraries");
        for(int i=0;i<libs.length();i++) if(libs.getJSONObject(i).getBoolean("personal")) {
            JSONObject receipt=client.run("save",payload.put("lib",i));
            JSONObject read=client.run("read",receipt.put("lib",i));
            if(!read.getString("text").equals(payload.getString("text"))) throw new Failure("回读不一致");
            return;
        }
        throw new Failure("请先加入个人知识库");
    }

    synchronized JSONObject query(JSONObject args) throws Exception {
        String session=args.optString("session");
        JSONArray sessions=new JSONArray(), rows=new JSONArray();
        String filter=session.isEmpty()?"":" WHERE s.id=?";
        try(Cursor c=db.rawQuery("SELECT s.*,(SELECT count(*) FROM lines WHERE session=s.id),(SELECT count(*) FROM lines WHERE session=s.id AND state='saved') FROM sessions s"+filter+" ORDER BY created DESC LIMIT 100",session.isEmpty()?null:new String[]{session})) {
            while(c.moveToNext()) {
                String id=c.getString(0),state=c.getString(3);
                if(state.equals("running") && !id.equals(MeetingService.current)) state="interrupted";
                sessions.put(obj("id",id,"created",c.getLong(1),"live",c.getInt(2)==1,"status",state,
                    "elapsed",id.equals(MeetingService.current)?MeetingService.position:c.getLong(4),"checks",c.getLong(5),"dropped",c.getInt(6),
                    "duration",c.getLong(7),"wall",c.getLong(8),"names",open(id,c.getBlob(9)),
                    "count",c.getInt(10),"saved",c.getInt(11)));
            }
        }
        if(!session.isEmpty() && sessions.length()>0) {
            LiveInput input=MeetingService.captureState;
            if(input!=null && session.equals(input.session))
                sessions.getJSONObject(0).put("input",input.snapshot());
            else try(Cursor c=db.rawQuery("SELECT counters FROM capture_summary WHERE session=?",new String[]{session})) {
                if(c.moveToFirst()) sessions.getJSONObject(0).put("input",open(session,c.getBlob(0)));
            }
            int after=Math.max(0,args.optInt("after"));
            try(Cursor c=db.rawQuery("SELECT l.*,(SELECT id FROM chapters WHERE session=l.session AND l.pos BETWEEN lo AND hi) FROM lines l WHERE session=? AND pos>? ORDER BY pos LIMIT 100",
                new String[]{session,String.valueOf(after)})) {
                while(c.moveToNext()) {
                    String id=c.getString(0);
                    rows.put(open(id,c.getBlob(6)).put("id",id).put("pos",c.getInt(2)).put("start",c.getLong(3))
                        .put("end",c.getLong(4)).put("voice",c.getInt(5)).put("state",c.getString(7)).put("chapter",c.getString(8)));
                }
            }
        }
        return obj("sessions",sessions,"rows",rows,"current",MeetingService.current,"auto",MeetingService.auto);
    }

    synchronized void revise(String id,String text,int voice) throws Exception {
        if(voice<0 || voice>24) throw new Failure("讲话人编号有误");
        if(text.trim().isEmpty() || text.length()>16000) throw new Failure("内容长度有误");
        try(Cursor c=db.rawQuery("SELECT content,session FROM lines WHERE id=? AND state='local'",new String[]{id})) {
            if(!c.moveToFirst()) throw new Failure("该片段已提交，请刷新");
            if(c.getString(1).equals(MeetingService.current)) throw new Failure("请在转写结束后修改");
            JSONObject value=open(id,c.getBlob(0));
            value.put("text",text).put("kind",value.has("highlight")?highlight(text,false):category(text));
            db.execSQL("UPDATE lines SET content=?,voice=? WHERE id=?",new Object[]{seal(id,value),voice,id});
        }
    }

    void exportText(String id,java.io.Writer writer) throws Exception {
        int offset=0,limit=Integer.MAX_VALUE;
        JSONObject names=null;
        while(offset<limit) {
            JSONObject data=query(obj("session",id,"after",offset));
            JSONObject session=data.getJSONArray("sessions").getJSONObject(0);
            if(names==null) {
                names=session.getJSONObject("names");
                limit=session.getInt("count");
                writer.write(names.optString("title","Hetero KB")+" · "+new Date(session.getLong("created"))+"\n\n");
            }
            JSONArray rows=data.getJSONArray("rows");
            if(rows.length()==0) break;
            for(int i=0;i<rows.length() && offset<limit;i++) {
                JSONObject row=rows.getJSONObject(i);
                long sec=row.getLong("start")/1000;
                int v=row.getInt("voice");
                String name=names.optString(String.valueOf(v),v>0?"讲话人 "+v:"未分配");
                writer.write(String.format(Locale.ROOT,"[%02d:%02d:%02d] %s (%s)\n%s\n\n",
                    sec/3600,sec/60%60,sec%60,name,row.getString("lang"),row.getString("text")));
                offset=row.getInt("pos");
            }
        }
    }

    synchronized void rename(String id,JSONObject names) throws Exception {
        db.execSQL("UPDATE sessions SET names=? WHERE id=?",new Object[]{seal(id,names),id});
    }

    synchronized void remove(String id) throws Exception {
        if(id.equals(MeetingService.current)) throw new Failure("请先停止本次采集");
        db.beginTransaction();
        try {
            Interpreter.forget(id);
            db.delete("capture_summary","session=?",new String[]{id});
            db.delete("chapters","session=?",new String[]{id});
            db.delete("lines","session=?",new String[]{id});
            db.delete("sessions","id=?",new String[]{id});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    synchronized void clear() throws Exception {
        if(MeetingService.current!=null) throw new Failure("请先停止转写或采集");
        Interpreter.forget(null);
        eraseKey();
        db.delete("capture_summary",null,null);
        db.delete("chapters",null,null);
        db.delete("lines",null,null);
        db.delete("sessions",null,null);
    }
}
