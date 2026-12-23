package com.heterokb.mobile;

import java.util.*;
import java.util.regex.*;

/** Rolling within-session context. Only cues from the first pass affect future decisions. */
final class Domain {
    static final String[][] TOPICS={
        {"数据系统","database|databases|query|queries|indexing|transactions|storage|metadata|cache|relational|data|tables|index|indexes|workload|disk|raid|datastore|sql|vector|数据库|查询|索引|存储|缓存",
         "SQL,PostgreSQL,MySQL,Redis,RocksDB,LevelDB,NoSQL,OLAP,OLTP,LSM tree,SSTable,memtable,vector search,join,partitioning,replication,sharding,transactions"},
        {"云与系统","cloud|clouds|workloads|memory|hardware|deploy|latency|throughput|server|architecture|cores|services|privacy|云端|部署|硬件|服务器|延迟|内存",
         "AWS,Azure,Kubernetes,Docker,API,CPU,GPU,VM,SSD,Linux,latency,throughput,SLA,bandwidth,virtual memory,filesystem,distributed systems,scalability,replication,container"},
        {"人工智能","model|models|training|inference|embeddings|neural|llm|模型|推理|训练|神经网络|向量",
         "AI,LLM,Transformer,PyTorch,GPU,embedding,RAG,attention,encoder,decoder,tokenizer,ChatGPT,DeepSeek,Qwen,vector search,gradient descent"},
        {"软件工程","code|coding|programming|debug|release|compiler|kernel|software|代码|发布|上线|软件|开发",
         "Git,GitHub,Java,JavaScript,Python,TypeScript,Android,React,Swift,API,SDK,HTTP,WebSocket,JSON,CI/CD,Linux,compiler"},
        {"项目与财务","budget|revenue|deadline|forecast|sales|investment|预算|营收|截止|交付|回款|投资|销售",
         "KPI,ROI,OKR,EBITDA,quarterly,year over year,cash flow,收入,成本,预算,交付,里程碑,回款,同比,环比,毛利率"}
    };
    private final double[] score=new double[TOPICS.length];
    private final List<String> custom=new ArrayList<>();
    private static final Pattern CAPS=Pattern.compile("\\b[A-Z][A-Z0-9]{2,9}\\b");
    private static final Pattern MIXED=Pattern.compile("\\b(?:[0-9]+[A-Za-z]+|[A-Z]+[0-9]+[A-Za-z]*)\\b");
    private final LinkedHashSet<String> seen=new LinkedHashSet<>(),pending=new LinkedHashSet<>();
    private long last;
    String label="";
    Domain(String hints) {
        for(String t:hints.split("[,，;；\\n]"))
            if(t.trim().matches("[\\p{L}\\p{N}_ .+/#-]{1,36}")) custom.add(t.trim());
    }
    String observe(String text,long start) {
        int top=-1;
        double best=.50;
        for(int i=0;i<TOPICS.length;i++) {
            score[i]=start-last>90000?0:score[i]*.58;
            for(String cue:TOPICS[i][1].split("\\|")) {
                if(cue.charAt(0)>127?text.contains(cue):Pattern.compile("\\b"+cue+"\\b",Pattern.CASE_INSENSITIVE).matcher(text).find())
                    score[i]=Math.min(5,score[i]+1);
            }
            if(score[i]>best) { best=score[i]; top=i; }
        }
        if(start-last>90000) { seen.clear();pending.clear(); }
        last=start;
        label=top>=0?TOPICS[top][0]:"";
        LinkedHashSet<String> hints=new LinkedHashSet<>(custom);
        hints.addAll(seen);
        if(top>=0) Collections.addAll(hints,TOPICS[top][2].split(","));
        Matcher m=CAPS.matcher(text);
        while(m.find()) {
            if(!pending.add(m.group())) seen.add(m.group());
            if(pending.size()>24) pending.remove(pending.iterator().next());
            if(seen.size()>4) seen.remove(seen.iterator().next());
        }
        List<String> list=new ArrayList<>();
        int size=0;
        for(String t:hints) {
            if(size+t.length()>165 || list.size()>=20) break;
            list.add(t);
            size+=t.length();
        }
        return String.join(",",list);
    }
    static boolean uncertain(String local,String alt,long ms) {
        if(ms<1000 || ms>23000) return false;
        String a=compact(local),b=compact(alt);
        if(a.length()<ms/650 || CAPS.matcher(local).find() || MIXED.matcher(local).find()) return true;
        if(a.equals(b)) return false;
        int max=Math.max(a.length(),b.length());
        if(max>1000) return false;
        int[] prev=new int[b.length()+1];
        for(int i=0;i<=b.length();i++) prev[i]=i;
        for(int i=1;i<=a.length();i++) {
            int next=prev[0]++;
            for(int j=1;j<=b.length();j++) {
                int before=prev[j];
                prev[j]=Math.min(Math.min(prev[j-1],before)+1,next+(a.charAt(i-1)==b.charAt(j-1)?0:1));
                next=before;
            }
        }
        return prev[b.length()]>=Math.max(2,.038*max);
    }
    private static String compact(String t) {
        return t.toLowerCase(Locale.ROOT).replaceAll("[^\\p{L}\\p{N}]","");
    }
}
