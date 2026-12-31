"""Inline Lambda for a single regional pool. Only the test action can boot it."""
import os
import re
import time
import uuid

import boto3
from botocore.exceptions import ClientError


def eligible(event, now):
    if not isinstance(event, dict) or set(event) != {
            'action', 'reason', 'run', 'snapshot', 'checked', 'deadline', 'weight', 'age', 'config'}:
        return False
    if event['action'] != 'test' or event['reason'] not in ('linux-required', 'overflow'):
        return False
    for field in ('run', 'snapshot'):
        try:
            if str(uuid.UUID(str(event[field]))) != event[field]:
                return False
        except ValueError:
            return False
    if any(type(event[k]) is not int for k in ('checked', 'deadline', 'weight', 'age')):
        return False
    return (0 <= now - event['checked'] <= 15 and now < event['deadline'] <= now + 3600
            and 0 <= event['age'] <= 3600 and 0 < event['weight'] <= 4)


def handler(event, context):
    pool, revision = os.environ['POOL'], os.environ['REVISION']
    status = event == {'action': 'status'}
    if not status and (not eligible(event, int(time.time())) or event['config'] != os.environ['CONFIG']):
        return {'state': 'no-eligible-test'}
    ec2 = boto3.client('ec2')
    rows = ec2.describe_instances(Filters=[
        {'Name': 'tag:RunnerPool', 'Values': [pool]},
        {'Name': 'instance-state-name', 'Values': ['pending', 'running', 'stopping', 'stopped']}])
    hosts = [i for r in rows['Reservations'] for i in r['Instances']]
    if rows.get('NextToken') or len(hosts) > 1:
        raise ValueError('ambiguous worker pool')
    result = {'pool': pool, 'state': 'absent', 'config': os.environ['CONFIG']}
    if hosts:
        worker, = hosts
        if (worker['InstanceType'] != os.environ['SIZE'] or worker['SubnetId'] != os.environ['SUBNET']
                or worker['ImageId'] != os.environ['AMI']
                or worker['IamInstanceProfile']['Arn'] != os.environ['PROFILE']
                or {g['GroupId'] for g in worker['SecurityGroups']} != {os.environ['GROUP']}):
            raise ValueError('unexpected instance in worker pool')
        result.update(state=worker['State']['Name'], instance=worker['InstanceId'])
        if result['state'] == 'running':
            try:
                ready = boto3.client('ssm').get_parameter(Name='/' + pool + '/ready')['Parameter']
            except ClientError as exc:
                if exc.response['Error']['Code'] != 'ParameterNotFound':
                    raise
            else:
                fields = ready['Value'].split()
                if (ready['LastModifiedDate'] >= worker['LaunchTime'] and len(fields) == 3
                        and fields[:2] == [worker['InstanceId'], 'ssh-ed25519']
                        and re.fullmatch('[A-Za-z0-9+/]{68}', fields[2])):
                    result['hostKey'] = ' '.join(fields[1:])
    if status or result['state'] not in ('absent', 'stopped'):
        return result
    if event['reason'] == 'overflow' and event['age'] < 30 and event['weight'] < 4:
        return {'state': 'wait-for-macs'}
    # Reject delayed invokes, including throttled retries. Never accept launch overrides.
    if not eligible(event, int(time.time())):
        return {'state': 'stale'}
    if result['state'] == 'absent':
        created = ec2.run_instances(MinCount=1, MaxCount=1, ClientToken=pool + '-' + revision,
                                    LaunchTemplate={'LaunchTemplateId': os.environ['TEMPLATE'],
                                                    'Version': revision})
        result['instance'] = created['Instances'][0]['InstanceId']
    else:
        ec2.start_instances(InstanceIds=[result['instance']])
    return dict(result, state='pending')
