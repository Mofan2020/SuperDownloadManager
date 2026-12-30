"""后端服务 API：HTTP JSON + SSE 事件流。

pywebview 客户端（Windows）与 SwiftUI 客户端（macOS）都通过这一层
跟后端通信；引擎、设置、历史、计划任务、浏览器派单、剪贴板监听都在
后端进程（sdmd）里。

入口：
    sdm.api.service    ServiceBridge（继承 GuiBridge，把事件转给 EventHub）
    sdm.api.server     APIHTTPServer（127.0.0.1:7958，Bearer token）
    sdm.api.client     APIClient（Python 侧的同步客户端）
    sdm.api.schema     设置项 schema（SwiftUI 动态设置页用）
"""
