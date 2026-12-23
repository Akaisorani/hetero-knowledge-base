package com.heterokb.mobile;

import android.content.Intent;
import java.util.*;
import org.json.*;
import static com.heterokb.mobile.Relay.*;

final class Client {
    private final Vault vault;
    private JSONObject state;

    Client(Vault vault) { this.vault=vault; }

    private JSONObject profile() throws Exception {
        if(!state.has("libraries")) return obj("speech",state.optJSONObject("speech"));
        JSONArray libs=state.getJSONArray("libraries"), visible=new JSONArray();
        for(int i=0;i<libs.length();i++) {
            JSONObject g=libs.getJSONObject(i);
            visible.put(obj("name",g.getString("name"),"personal",g.getBoolean("personal"),
                "write",g.getBoolean("write"),"device",g.getString("device_id")));
        }
        return obj("libraries",visible,"server",state.getString("server"),"user",state.getString("user"),
            "history",state.optJSONArray("history"),"hasKey",state.has("key"),"speech",state.optJSONObject("speech"));
    }

    private JSONObject join(String op,JSONObject a) throws Exception {
        if(state.has("libraries")) throw new Failure("请先断开当前连接");
        String gateway=a.getString("gateway").trim();
        String server=a.getString("server").replaceAll("[ -]","").toUpperCase(Locale.ROOT);
        String code=a.getString("code").replaceAll("[ -]","").toUpperCase(Locale.ROOT);
        String route=resolve(gateway,server);
        try(Relay r=new Relay(gateway,route)) {
            String host=r.verify(code);
            JSONObject listing=r.request("/v1/workspaces",code,host,null);
            if(!host.equals(listing.getString("host_id"))) throw new Failure("主机身份不一致");
            if(op.equals("discover")) return listing;
            JSONArray ids=a.getJSONArray("ids"), extra=new JSONArray();
            for(int i=1;i<ids.length();i++) extra.put(ids.getString(i));
            Map<String,String> names=new HashMap<>();
            JSONArray spaces=listing.getJSONArray("workspaces");
            for(int i=0;i<spaces.length();i++) {
                JSONObject space=spaces.getJSONObject(i);
                names.put(space.getString("workspace_id"),space.getString("name"));
            }
            for(int i=0;i<ids.length();i++)
                if(!names.containsKey(ids.getString(i))) throw new Failure("共享已变更，请重新获取");
            String proof=a.optString("proof").trim();
            JSONObject body=obj("username",a.getString("user").trim(),"workspace_id",ids.getString(0),"additional",extra);
            if(proof.startsWith("pair-")) body.put("transfer_code",proof.substring(5));
            else if(!proof.isEmpty()) body.put("recovery_key",proof);
            JSONObject result=r.request("/v1/enroll",code,host,body);
            if(!host.equals(result.getString("host_id"))) throw new Failure("主机身份不一致");
            JSONArray libs=result.getJSONArray("libraries");
            for(int i=0;i<libs.length();i++) {
                JSONObject g=libs.getJSONObject(i);
                g.put("name",g.getBoolean("personal")?"个人知识库":names.get(g.getString("workspace_id")));
            }
            JSONObject next=obj("gateway",gateway,"route",route,"host",host,"server",server,
                "libraries",libs,"user",result.getString("username"));
            if(!result.isNull("recovery_key")) next.put("key",result.getString("recovery_key"));
            else if(!proof.startsWith("pair-") && !proof.isEmpty()) next.put("key",proof);
            vault.save(next);
            state=next;
            return profile();
        }
    }

    private JSONObject grant(JSONObject ref) throws JSONException {
        return state.getJSONArray("libraries").getJSONObject(ref.getInt("lib"));
    }

    private JSONObject reference(JSONObject ref) throws JSONException {
        return obj("object_id",ref.getString("object_id"),"file_version",ref.getLong("file_version"));
    }

    private JSONObject search(Relay r,JSONObject a) throws Exception {
        JSONArray scope=a.getJSONArray("scope"), hits=new JSONArray(), notices=new JSONArray();
        List<JSONArray> groups=new ArrayList<>();
        JSONArray overflow=new JSONArray();
        String query=a.getString("query");
        for(int i=0;i<scope.length();i++) {
            int lib=scope.getInt(i);
            JSONObject g=state.getJSONArray("libraries").getJSONObject(lib);
            for(String tool:new String[]{"recall_memories","search_knowledge"}) {
                if(g.getBoolean("personal") && tool.equals("search_knowledge")) continue;
                boolean revisions=g.getBoolean("personal") && a.optBoolean("revisions");
                JSONObject args=obj("query",query,"limit",revisions?24:6,"retrieval_mode","hybrid");
                try {
                    JSONObject result;
                    try { result=r.tool(g,tool,args); }
                    catch(Failure e) {
                        if(e.status!=400 || !tool.equals("search_knowledge")) throw e;
                        result=r.tool(g,tool,args.put("retrieval_mode","lexical"));
                        notices.put(g.getString("name")+" 已改用关键词检索");
                    }
                    JSONArray rows=result.getJSONArray("citations");
                    for(int j=0;j<rows.length();j++) rows.getJSONObject(j).put("lib",lib);
                    if(revisions) for(int j=6;j<rows.length();j++) overflow.put(rows.get(j));
                    groups.add(rows);
                } catch(Failure e) {
                    notices.put(g.getString("name")+" · "+e.getMessage());
                    if(e.status==401) break;
                }
            }
        }
        // Preserve the server ranking within each channel, but put stronger lexical
        // matches first within a tie, irrespective of the enrollment order.
        groups.sort((left,right)->Integer.compare(overlap(query,right),overlap(query,left)));
        for(int j=0;j<6;j++)
            for(JSONArray group:groups) if(j<group.length() && hits.length()<18) hits.put(group.get(j));
        return obj("hits",hits,"notices",notices,"overflow",overflow);
    }

    private static int overlap(String query,JSONArray rows) {
        if(rows.length()==0) return -1;
        String line=rows.optJSONObject(0).optString("excerpt").replaceAll("\\s+","");
        int total=0;
        for(int i=1;i<query.length();i++)
            if(line.contains(query.substring(i-1,i+1))) total++;
        return total;
    }

    JSONObject review(float[] audio,String terms,String local,String alternate,boolean far,boolean ai,boolean english,boolean gpu) throws Exception {
        if(state==null) state=vault.load();
        JSONArray libs=state.getJSONArray("libraries");
        for(int i=0;i<libs.length();i++) if(libs.getJSONObject(i).getBoolean("personal")) {
            byte[] pcm=new byte[2*audio.length];
            for(int j=0;j<audio.length;j++) {
                int x=Math.max(-32768,Math.min(32767,Math.round(audio[j]*32768)));
                pcm[2*j]=(byte)x;
                pcm[2*j+1]=(byte)(x>>8);
            }
            JSONObject args=obj("consent","review-clip-v1","pcm",Base64.getUrlEncoder().encodeToString(pcm),
                "terms",terms.isEmpty()?new JSONArray():new JSONArray(Arrays.asList(terms.split(","))),"far",far,"english",english);
            if(gpu) args.put("gpu","operator-gpu-v1");
            if(ai) args.put("proofread","deepseek-speech-v1");
            if(ai || gpu) args.put("local",local).put("alternate",alternate);
            try(Relay r=new Relay(state.getString("gateway"),state.getString("route"))) {
                return r.tool(libs.getJSONObject(i),"review_speech_clip",args);
            }
        }
        throw new Failure("请先加入知识库");
    }

    // Only switches are remembered within this enrollment, never audio or session terms.
    void rememberSpeech(boolean live,Intent intent) throws Exception {
        if(state==null) state=vault.load();
        JSONObject prefs=state.optJSONObject("speech");
        if(prefs==null) prefs=obj();
        JSONObject flags=obj();
        for(String key:new String[]{"selective","auto","review","gpu","proofread","far","dialogue"})
            flags.put(key,intent.getBooleanExtra(key,false));
        state.put("speech",prefs.put(live?"live":"file",flags));
        vault.save(state);
    }

    JSONObject keepAll() throws Exception {
        if(state==null) state=vault.load();
        JSONObject speech=state.optJSONObject("speech");
        if(speech==null) speech=obj();
        JSONObject live=speech.optJSONObject("live");
        if(live==null) live=obj();
        state.put("speech",speech.put("live",live.put("selective",false)));
        vault.save(state);
        return speech;
    }

    JSONObject run(String op,JSONObject a) throws Exception {
        if(op.equals("erase")) { vault.erase(); state=obj(); return state; }
        if(state==null) state=vault.load();
        switch(op) {
            case "terms": return obj("choices",new Terms().suggest(a));
            case "profile": return profile();
            case "key": return obj("key",state.getString("key"));
            case "history":
                state.put("history",a.getJSONArray("history"));
                vault.save(state);
                return obj();
            case "discover": case "join": return join(op,a);
        }
        try(Relay r=new Relay(state.getString("gateway"),state.getString("route"))) {
            switch(op) {
                case "version": {
                    JSONObject info=r.request("/v1/info",null,null,null);
                    if(!state.getString("host").equals(info.getString("host_id"))) throw new Failure("服务器身份已变化");
                    return compatibility(info);
                }
                case "search": return search(r,a);
                case "answer":
                    JSONArray refs=a.getJSONArray("refs"), list=new JSONArray();
                    for(int i=0;i<refs.length();i++) {
                        JSONObject ref=refs.getJSONObject(i);
                        list.put(reference(ref).put("token",grant(ref).getString("token")));
                    }
                    return r.tool(grant(refs.getJSONObject(0)),"synthesize_answer",
                        obj("references",list,"query",a.getString("query"),"previous",a.optString("previous"),
                            "consent",a.getString("consent")));
                case "notes":
                    JSONObject owner=grant(a);
                    if(!owner.getBoolean("personal")) throw new Failure("请选择个人库");
                    JSONObject page=obj();
                    if(a.has("before")) page.put("before",a.getString("before"));
                    return r.tool(owner,"list_private_notes",page);
                case "read": return r.tool(grant(a),"get_evidence",reference(a));
                case "save":
                    JSONObject g=grant(a);
                    if(!g.getBoolean("personal")) throw new Failure("只能写入个人知识库");
                    String id=a.getString("id");
                    return r.tool(g,"apply_knowledge_change",obj("kind","memory.put","expected_revision",0,
                        "record_id",id,"idempotency_key",id,"title",(a.optBoolean("autoKind")?Highlights.title(a.getString("text"))+" · ":"")+a.getString("title"),
                        "text",a.getString("text"),"visibility","private","evidence",new JSONArray()));
                default: throw new Failure("未知操作");
            }
        }
    }
}
