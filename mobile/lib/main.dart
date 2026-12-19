import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_wkwebview/webview_flutter_wkwebview.dart';

const server = String.fromEnvironment(
  'ELDERCAM_ORIGIN',
  defaultValue: 'https://eldercam.live',
);

void main() => runApp(const ElderCam());

class ElderCam extends StatelessWidget {
  const ElderCam({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'ElderCam',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(colorSchemeSeed: const Color(0xff5538a2)),
      darkTheme: ThemeData(
        brightness: Brightness.dark,
        colorSchemeSeed: const Color(0xffb39bea),
      ),
      home: const ElderCamWindow(),
    );
  }
}

class ElderCamWindow extends StatefulWidget {
  const ElderCamWindow({super.key});

  @override
  State<ElderCamWindow> createState() => _ElderCamWindowState();
}

class _ElderCamWindowState extends State<ElderCamWindow>
    with WidgetsBindingObserver {
  static const _paths = {'/mobile', '/mobile/dashboard'};
  static const _connectionError = 'Check your connection and try again.';
  final Uri? _origin = _serverOrigin();
  late final WebViewController _web;
  bool _loading = true;
  String? _failure;
  bool _paused = false;

  static Uri? _serverOrigin() {
    final uri = Uri.tryParse(server);
    if (uri == null || uri.host.isEmpty || uri.userInfo.isNotEmpty) return null;
    if (uri.hasQuery || uri.hasFragment || !{'', '/'}.contains(uri.path)) {
      return null;
    }
    final loopback = {'localhost', '127.0.0.1', '::1'}.contains(uri.host);
    return uri.scheme == 'https' ||
            kDebugMode && loopback && uri.scheme == 'http'
        ? uri
        : null;
  }

  bool _allows(String? url) {
    final uri = Uri.tryParse(url ?? '');
    return _origin != null &&
        uri != null &&
        uri.scheme == _origin.scheme &&
        uri.host == _origin.host &&
        uri.port == _origin.port &&
        uri.userInfo.isEmpty &&
        _paths.contains(uri.path);
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    if (_origin == null) return;
    final params = WebViewPlatform.instance is WebKitWebViewPlatform
        ? WebKitWebViewControllerCreationParams(allowsInlineMediaPlayback: true)
        : const PlatformWebViewControllerCreationParams();
    _web = WebViewController.fromPlatformCreationParams(
      params,
      onPermissionRequest: (request) => unawaited(_requestMicrophone(request)),
    );
    unawaited(_open());
  }

  Future<void> _open() async {
    await _web.setJavaScriptMode(JavaScriptMode.unrestricted);
    await _web.setNavigationDelegate(
      NavigationDelegate(
        onNavigationRequest: (request) =>
            request.isMainFrame && _allows(request.url)
            ? NavigationDecision.navigate
            : NavigationDecision.prevent,
        onPageStarted: (_) => _state(loading: true),
        onPageFinished: (_) {
          if (_failure != null) return;
          _state(loading: false);
          if (_paused) unawaited(_dispatch('eldercam-pause'));
        },
        onHttpError: (error) {
          final requestUrl = error.request?.uri;
          if (!_loading || (requestUrl != null && !_allows('$requestUrl'))) {
            return;
          }
          final status = error.response?.statusCode;
          if (status == null || status < 400) return;
          _state(
            loading: false,
            failure: status == 404
                ? 'Mobile access is unavailable at this ElderCam address.'
                : 'The ElderCam service is temporarily unavailable.',
          );
        },
        onWebResourceError: (error) {
          if (error.isForMainFrame == true) {
            _state(loading: false, failure: _connectionError);
          }
        },
      ),
    );
    await _loadHome();
  }

  Future<void> _loadHome() async {
    _state(loading: true);
    try {
      await _web.loadRequest(_origin!.replace(path: '/mobile'));
    } catch (_) {
      _state(loading: false, failure: _connectionError);
    }
  }

  void _state({required bool loading, String? failure}) {
    if (!mounted) return;
    setState(() {
      _loading = loading;
      _failure = failure;
    });
  }

  Future<void> _requestMicrophone(WebViewPermissionRequest request) async {
    final isMicrophone =
        request.types.length == 1 &&
        request.types.contains(WebViewPermissionResourceType.microphone);
    if (!isMicrophone || _paused || !_allows(await _web.currentUrl())) {
      await request.deny();
      return;
    }
    final permission = await Permission.microphone.request();
    if (permission.isGranted && _allows(await _web.currentUrl())) {
      await request.grant();
    } else {
      await request.deny();
    }
  }

  Future<void> _dispatch(String event) async {
    try {
      if (_allows(await _web.currentUrl())) {
        await _web.runJavaScript('window.dispatchEvent(new Event("$event"));');
      }
    } catch (_) {
      // The page may be navigating or the operating system may have paused it.
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (_origin == null) return;
    if (state == AppLifecycleState.resumed) {
      _paused = false;
      unawaited(_dispatch('eldercam-resume'));
    } else if (state == AppLifecycleState.hidden ||
        state == AppLifecycleState.paused) {
      _paused = true;
      unawaited(_dispatch('eldercam-pause'));
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final invalid = _origin == null;
    return Scaffold(
      body: SafeArea(
        child: Stack(
          children: [
            if (!invalid)
              Positioned.fill(child: WebViewWidget(controller: _web)),
            if (_loading && !invalid)
              const Align(
                alignment: Alignment.topCenter,
                child: LinearProgressIndicator(),
              ),
            if (_failure != null || invalid)
              Positioned.fill(
                child: ColoredBox(
                  color: Theme.of(context).colorScheme.surface,
                  child: Center(
                    child: Padding(
                      padding: const EdgeInsets.all(24),
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          const Icon(Icons.favorite_border_rounded, size: 40),
                          const SizedBox(height: 16),
                          Text(
                            'Connect to ElderCam',
                            style: Theme.of(context).textTheme.headlineSmall,
                          ),
                          const SizedBox(height: 8),
                          Text(
                            invalid
                                ? 'The configured ElderCam address is invalid.'
                                : _failure!,
                            textAlign: TextAlign.center,
                          ),
                          if (!invalid) ...[
                            const SizedBox(height: 16),
                            FilledButton(
                              onPressed: _loadHome,
                              child: const Text('Try again'),
                            ),
                          ],
                        ],
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}
