package com.heterokb.mobile;

import java.util.*;
import java.util.regex.Pattern;

/** Small offline nearest-neighbour classifier with character n-grams.
 * These authored examples are its entire training set. No user data is retained.
 * Uncertain predictions may affect local tags only, never authorize an upload. */
final class Highlights {
    private static final String[] SEEDS={
        "嗯啊|哦哦|哈哈哈哈|喂喂|哎呀|那个那个|就是说那个|你好|你好你好|好吧|好的|知道了|没什么|听得到吗|拜拜|谢谢|ok|okay|uh huh|well um|thank you|こんにちは|감사합니다",
        "我今天很开心|我明早要赶车|我不吃辣|我想去海边|妈妈周五来家里|晚上一起吃饭|周日一起看电影|下午去拿快递|下个月去深圳出差|我这周住在酒店|我最爱喝热茶|有空给爸爸打电话|给孩子买牛奶|一会儿去买菜|我把钥匙放桌上了|今晚早点睡|晚饭在家吃|宝贝该起床了|记一下会议时间|下班去健身|明早八点见|帮我订张票|周末回家|我下次还要去|我想学吉他|我最近在读书|my favourite drink|we are going on holiday|I need to buy milk|meet me at noon|今夜帰ります|우리 가족",
        "接口使用说明|数学中的定理|实验结果表明|研究方法和论文|这门课主要介绍|系统支持离线导入|数据库索引的作用|服务器的端口|安装教程|备份操作步骤|项目交付文档|使用方法如下|产品价格和规格|店铺地址是|地铁站出口|图书馆开放时间|how to install|the algorithm uses|project documentation"
    };
    private static final Pattern FILL=Pattern.compile("(?:嗯|啊|哦|呃|唔|哎|哈|唉|呀|喂|噢|额|呐|那个|这个|um|uh|hm)+");
    private static final Pattern PERSONAL=Pattern.compile("我们|我(?:的|打算|爱|要|去|准备|不|想|会|在|喜欢|得|叫|对|是|家|刚|已经|上次)|帮我|提醒|记一下|记住|别忘|偏好|过敏|约好|待办|下周|明早|明天|今晚|周末|一起去|[点时]见|\\b(?:i|we|my|our|remind)\\b",Pattern.CASE_INSENSITIVE);
    private static final Pattern FACT=Pattern.compile("定义|定理|原理|公式|指的是|操作步骤|研究表明|决议|结论|截止|预算|负责|发布版本|版本发布|算法");
    private static final List<Map<String,Double>> samples=new ArrayList<>();
    private static final List<Integer> classes=new ArrayList<>();
    static {
        for(int i=0;i<SEEDS.length;i++) for(String phrase:SEEDS[i].split("\\|")) {
            samples.add(features(clean(phrase)));
            classes.add(i);
        }
    }
    private static String clean(String s) {
        return s.substring(0,Math.min(s.length(),512)).toLowerCase(Locale.ROOT).replaceAll("[^\\p{L}\\p{N}]","");
    }
    private static Map<String,Double> features(String s) {
        Map<String,Double> v=new HashMap<>();
        for(int i=0;i<s.length();i++) for(int n=1;n<=3 && i+n<=s.length();n++)
            v.put(s.substring(i,i+n),n==1?.55:1.);
        double norm=0;
        for(double x:v.values()) norm+=x*x;
        double size=Math.sqrt(norm);
        v.replaceAll((k,x)->x/size);
        return v;
    }
    private static int predict(String text) {
        String s=clean(text);
        if(s.isEmpty() || FILL.matcher(s).matches()) return 0;
        if(FACT.matcher(text).find()) return 2;
        if(PERSONAL.matcher(text).find()) return 1;
        Map<String,Double> v=features(s);
        double[] scores=new double[3];
        for(int i=0;i<samples.size();i++) {
            double dot=0;
            for(Map.Entry<String,Double> e:samples.get(i).entrySet())
                dot+=e.getValue()*v.getOrDefault(e.getKey(),0.);
            int k=classes.get(i);
            scores[k]=Math.max(scores[k],dot);
        }
        if(scores[0]>.78 && scores[0]>Math.max(scores[1],scores[2])) return 0;
        if(scores[1]>.20 && scores[1]>scores[2]+.035) return 1;
        if(scores[2]>.20) return 2;
        return -1;
    }
    static String title(String text) { return predict(text)==1?"个人记忆":"知识笔记"; }
    static String tag(String text,boolean compact) {
        int k=predict(text);
        if(k==0 || (k<0 && compact && clean(text).length()<4)) return "";
        return k==2?"知识":"记忆";
    }
}
