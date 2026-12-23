package com.heterokb.mobile;

public final class DomainTest {
    public static void main(String[] args) {
        Domain context=new Domain("Example Labs,天河, <bad>");
        String first=context.observe("The database used a cache and SQL.",0);
        assert first.contains("PostgreSQL") && first.startsWith("Example Labs,天河");
        assert !first.contains("<bad>");
        assert context.observe("We plan the next one.",16000).contains("OLTP");
        assert context.observe("预算和营收本月同比变化",33000).contains("ROI");
        assert context.observe("Just a chat.",130000).equals("Example Labs,天河");
        assert Domain.uncertain("Please deploy the next stage.","Please deploy the test stage.",4000);
        assert !Domain.uncertain("Same words.","same words",2000);
        assert !Domain.uncertain("API","What?",600);
        assert Domain.uncertain("查询模型更新速度","查询模型推理速度",2400);
        assert Domain.uncertain("Use SQL now.","Use SQL now.",2000);
        assert Domain.uncertain("In the L2 cache","In the L2 cache",3000);
        assert Domain.uncertain("That 4K display","That 4K display",3000);
        System.out.println("PASS rolling domain, expiry, uncertainty and user vocabulary");
    }
}
