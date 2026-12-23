package com.heterokb.mobile;

public final class HighlightsTest {
    public static void main(String[] args) {
        for(String text:new String[]{"明天下午给张医生回电","我不喝咖啡","我们一月去日本旅行","帮我留个位置","周末看展","我对花生过敏","I prefer a quiet room"})
            assert Highlights.title(text).equals("个人记忆"):text;
        for(String text:new String[]{"一阶逻辑的定义","Python 安装教程","矩阵乘法满足结合律","课程大纲与项目验收说明"})
            assert Highlights.title(text).equals("知识笔记"):text;
        for(String text:new String[]{"嗯嗯。","啊…","喂喂","好的","谢谢。","uh huh"})
            assert Highlights.tag(text,false).isEmpty():text;
        for(String text:new String[]{"下雨了","晚点见","去睡觉","钥匙在包里","去公园散步吧"})
            assert !Highlights.tag(text,false).isEmpty():text;
        for(String text:new String[]{"开饭了啊","今天聚餐","你把这个记录一下","周末去爬山"})
            assert !Highlights.tag(text,true).isEmpty():text;
        System.out.println("PASS offline classifications, filler rejection and short dialogue");
    }
}
