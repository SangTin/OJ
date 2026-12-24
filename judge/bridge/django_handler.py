import json
import logging
import struct

from django import db

from judge.bridge.base_handler import Disconnect, ZlibPacketHandler

logger = logging.getLogger('judge.bridge')
size_pack = struct.Struct('!I')


class DjangoHandler(ZlibPacketHandler):
    def __init__(self, request, client_address, server, judges):
        super().__init__(request, client_address, server)

        self.handlers = {
            'submission-request': self.on_submission,
            'custom-run-request': self.on_custom_run,
            'terminate-custom-run': self.on_custom_run_termination,
            'terminate-submission': self.on_termination,
            'disconnect-judge': self.on_disconnect_request,
            'disable-judge': self.on_disable_judge,
            'judge-roles': self.on_judge_roles,
        }
        self.judges = judges

    def send(self, data):
        super().send(json.dumps(data, separators=(',', ':')))

    def on_packet(self, packet):
        packet = json.loads(packet)
        try:
            result = self.handlers.get(packet.get('name', None), self.on_malformed)(packet)
        except Exception:
            logger.exception('Error in packet handling (Django-facing)')
            result = {'name': 'bad-request'}
        self.send(result)
        raise Disconnect()

    def on_submission(self, data):
        id = data['submission-id']
        problem = data['problem-id']
        storage = data['storage']
        language = data['language']
        source = data['source']
        judge_id = data['judge-id']
        priority = data['priority']
        banned_judges = data['banned-judges']
        if not self.judges.check_priority(priority):
            return {'name': 'bad-request'}
        self.judges.judge(id, problem, storage, language, source, judge_id, priority, banned_judges)
        return {'name': 'submission-received', 'submission-id': id}

    def on_termination(self, data):
        return {'name': 'submission-received', 'judge-aborted': self.judges.abort(data['submission-id'])}

    def on_custom_run(self, data):
        run_id = data['run-id']
        queued = self.judges.custom_run(
            run_id,
            data['language'],
            data['source'],
            data.get('stdin', ''),
            data.get('expected-output'),
            data.get('time-limit', 5),
            data.get('memory-limit', 262144),
        )
        if not queued:
            return {'name': 'custom-run-rejected', 'run-id': run_id}
        return {'name': 'custom-run-received', 'run-id': run_id}

    def on_custom_run_termination(self, data):
        return {'name': 'custom-run-received', 'run-id': data['run-id'],
                'judge-aborted': self.judges.abort_custom_run(data['run-id'])}

    def on_disconnect_request(self, data):
        judge_id = data['judge-id']
        force = data['force']
        self.judges.disconnect(judge_id, force=force)

    def on_disable_judge(self, data):
        judge_id = data['judge-id']
        is_disabled = data['is-disabled']
        self.judges.update_disable_judge(judge_id, is_disabled)

    def on_judge_roles(self, data):
        self.judges.update_judge_roles(data['judge-id'], data['grades-submissions'], data['runs-code'])

    def on_malformed(self, packet):
        logger.error('Malformed packet: %s', packet)

    def on_cleanup(self):
        db.connection.close()
