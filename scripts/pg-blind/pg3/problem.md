报表系统做按组排序的预览，调用方可将行数上限设置为 0。线上核查发现，有多个组并且把下一条备注参与文本计算时，处理某些不需要输出的行时仍可能访问先前计算过的无效值。普通结果计数未必能暴露，请定位错误的执行状态转换，提出可用断言观测的中间量。不得为了规避错误而取消整类优化。
SELECT * FROM (SELECT row_number() OVER (PARTITION BY dept ORDER BY id) AS n, lead(memo) OVER (PARTITION BY dept ORDER BY id)||' / next' AS label FROM payroll) s WHERE n < 1;
payroll(dept integer,id integer,memo text) 有多个部门、每个部门有多行。
