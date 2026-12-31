"""Serialized EC2 Mac dispatcher. A scheduled sweep can retire, never start, capacity."""
import os
import re
import time
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


DAY = 24 * 3600
BOOT_LIMIT = 3600
BOOT_BUDGET = 25 * 60
# Stop admitting work at 24h. Allow the maximum queue (1h), job (6h)
# and transfer/collection margin before enforcing retirement without SSH.
DRAIN = 8 * 3600
# Allow for the last termination and up to 4.5h of host scrubbing.
OVERDUE = DAY + DRAIN + 5 * 3600
RELEASED = ('released', 'released-permanent-failure')
TRANSIENT_LAUNCH = ('RequestLimitExceeded', 'InsufficientInstanceCapacity', 'InsufficientHostCapacity',
                    'InsufficientCapacityOnHost')
REFUSALS = ('UnauthorizedOperation', 'HostLimitExceeded', 'InvalidQuantity', 'InsufficientHostCapacity',
            'InsufficientInstanceCapacity', 'InvalidHostConfiguration', 'UnsupportedHostConfiguration',
            'Unsupported', 'UnsupportedOperation', 'InvalidParameterValue', 'InvalidParameterCombination',
            'InvalidInstanceType', 'InvalidAvailabilityZone', 'OptInRequired', 'AccountBlocked',
            'Blocked', 'PendingVerification', 'RequestLimitExceeded')


def eligible(event, now):
    if not isinstance(event, dict) or set(event) - {'verifiedKey', 'retry'} != {
            'action', 'reason', 'run', 'snapshot', 'checked', 'deadline', 'weight', 'age', 'config', 'device',
            'dedicatedHost', 'instance'}:
        return False
    if (event['action'] != 'test' or event['config'] != os.environ['CONFIG']
            or event['device'] != os.environ['DEVICE']
            or 'verifiedKey' in event and not event['instance']
            or 'retry' in event and (event['retry'] is not True or not event['dedicatedHost'] or event['instance'])
            or event['reason'] not in ('macos-required', 'overflow')
            or event['dedicatedHost'] != '' and not re.fullmatch('h-[0-9a-f]{17}', str(event['dedicatedHost']))
            or event['instance'] != '' and (not event['dedicatedHost']
                                            or not re.fullmatch('i-[0-9a-f]{17}', str(event['instance'])))):
        return False
    try:
        if any(str(uuid.UUID(str(event[k]))) != event[k] for k in ('run', 'snapshot')):
            return False
    except ValueError:
        return False
    if any(type(event[k]) is not int for k in ('checked', 'deadline', 'weight', 'age')):
        return False
    return (0 <= now - event['checked'] <= 15 and now < event['deadline'] <= now + 3600
            and 0 <= event['age'] <= 3600 and 0 < event['weight'] <= 4
            and (event['reason'] == 'macos-required' or event['age'] >= 30 or bool(event['instance'])))


def owned_host(ec2, pool, lease):
    # Recover an allocation whose response was lost using the original token.
    rows = ec2.describe_hosts(Filter=[{'Name': 'tag-key', 'Values': ['RunnerPool']}])
    hosts = [h for h in rows['Hosts'] if {'Key': 'RunnerPool', 'Value': pool} in h['Tags']
             and (h['State'] not in RELEASED or lease and h.get('ClientToken') == lease['Token'])]
    if rows.get('NextToken') or len(hosts) > 1:
        raise ValueError('ambiguous Mac pool')
    if not hosts:
        return None
    host, = hosts
    if (not lease or host.get('ClientToken') != lease['Token']
            or host['HostId'] != lease.get('Host', host['HostId'])
            or host['OwnerId'] != os.environ['ACCOUNT'] or host['AutoPlacement'] != 'off'
            or host['AvailabilityZone'] != os.environ['ZONE']
            or host['HostProperties']['InstanceType'] != os.environ['SIZE']):
        raise ValueError('unexpected Dedicated Host')
    return host


def worker_token(lease):
    return ('retry-' if lease.get('Retry') else 'worker-') + lease['Token']


def forget_released(table, lease):
    # A concurrent, reviewed removal must keep the allocation gate closed.
    if not lease.get('Removing'):
        key = {'Pool': lease['Pool']}
        guard = dict(ConditionExpression='#token = :token AND attribute_not_exists(#removing)',
                     ExpressionAttributeNames={'#token': 'Token', '#removing': 'Removing'},
                     ExpressionAttributeValues={':token': lease['Token']})
        # A local Mac can win during startup. A healthy boot nobody tried
        # to use isn't evidence of a broken SSH configuration.
        unused = lease.get('Booted') and not lease.get('LoginStarted')
        if lease.get('Attempted') and not (lease.get('Ready') or unused):
            table.put_item(Item=dict(key, Blocked=True), **guard)
        else:
            table.delete_item(Key=key, **guard)


def worker_on(ec2, pool, host, lease):
    rows = ec2.describe_instances(Filters=[
        {'Name': 'tag:RunnerPool', 'Values': [pool]},
        {'Name': 'instance-state-name', 'Values': ['pending', 'running', 'stopping', 'stopped',
                                                   'shutting-down', 'terminated']}])
    workers = [i for r in rows['Reservations'] for i in r['Instances']
               if i['State']['Name'] != 'terminated' or (
                   not lease.get('Retiring') and i.get('ClientToken') == worker_token(lease)
                   and i['InstanceId'] == lease.get('Instance', i['InstanceId']))]
    if rows.get('NextToken') or len(workers) > 1:
        raise ValueError('ambiguous Mac worker')
    if not workers:
        return None
    worker, = workers
    # EC2 can drop the profile and network fields after termination. This
    # token-matched record is evidence of death only, never a mutation target.
    if worker['State']['Name'] == 'terminated':
        return worker
    if (worker['Placement'].get('HostId') != host['HostId'] or worker['Placement']['Tenancy'] != 'host'
            or worker['InstanceId'] != lease.get('Instance', worker['InstanceId'])
            or worker.get('ClientToken') != worker_token(lease)
            or worker['InstanceType'] != os.environ['SIZE'] or worker['SubnetId'] != os.environ['SUBNET']
            or worker['ImageId'] != os.environ['AMI']
            or worker['IamInstanceProfile']['Arn'] != os.environ['PROFILE']
            or {g['GroupId'] for g in worker['SecurityGroups']} != {os.environ['GROUP']}):
        raise ValueError('unexpected Mac worker')
    return worker


def connected(ssm, worker):
    # A successful PutParameter is not proof that the Session Manager agent
    # is online. Never hand out the SSH key for an unreachable worker.
    target = worker['InstanceId']
    try:
        status = ssm.get_connection_status(Target=target)
    except ClientError as exc:
        if exc.response['Error']['Code'] in ('TargetNotConnected', 'InvalidInstanceId'):
            return False
        raise
    return status.get('Target') == target and status.get('Status') == 'connected'


def ready_key(ssm, pool, worker):
    try:
        ready = ssm.get_parameter(Name='/' + pool + '/ready')['Parameter']
    except ClientError as exc:
        if exc.response['Error']['Code'] == 'ParameterNotFound':
            return None
        raise
    fields = ready['Value'].split()
    # Never admit a bootstrap reporting after the failed-boot cleanup window.
    age = (ready['LastModifiedDate'] - worker['LaunchTime']).total_seconds()
    if (0 <= age < BOOT_LIMIT and len(fields) == 3 and fields[:2] == [worker['InstanceId'], 'ssh-ed25519']
            and re.fullmatch('[A-Za-z0-9+/]{68}', fields[2])):
        return ' '.join(fields[1:])


def allocate(ec2, table, pool, event):
    # Write before issuing the one billable mutation. A lost response, a
    # suspended controller or an eventually consistent EC2 read cannot bill
    # a second host. Only the scheduled reconciler clears a successful lease.
    token = str(uuid.uuid4())
    key = {'Pool': pool}
    lease = dict(key, Token=token, Created=int(time.time()))
    # POOL is a DynamoDB reserved word, including in condition expressions.
    table.put_item(Item=lease, ConditionExpression='attribute_not_exists(#pool)',
                   ExpressionAttributeNames={'#pool': 'Pool'})
    now = int(time.time())
    if not eligible(event, now) or event['deadline'] - now < BOOT_BUDGET:
        table.delete_item(Key=key)
        return {'state': 'stale'}
    try:
        hosts = ec2.allocate_hosts(InstanceType=os.environ['SIZE'], AvailabilityZone=os.environ['ZONE'],
                                   HostMaintenance='off', HostRecovery='off',
                                   AutoPlacement='off', Quantity=1, ClientToken=token,
                                   TagSpecifications=[{'ResourceType': 'dedicated-host', 'Tags': [
                                       {'Key': 'RunnerPool', 'Value': pool}, {'Key': 'Project', 'Value': 't-runners'}]}])
    except ClientError as exc:
        # An ambiguous service/transport error must keep the lease.
        code = exc.response['Error']['Code']
        if code in REFUSALS:
            table.delete_item(Key=key)
            return {'state': 'refused', 'code': code}
        raise
    host, = hosts['HostIds']
    table.put_item(Item=dict(lease, Host=host))
    return {'state': 'allocating', 'dedicatedHost': host}


def handler(event, context):
    result = dispatch(event)
    if event == {'action': 'sweep'}:
        # Only completed reconciliation counts toward the retirement alarm.
        if result.pop('overdue', False):
            print('MacSweepOverdue')
        else:
            print('MacSweepUnconfirmed' if result['state'] == 'unconfirmed' else 'MacSweepOK')
    return result


def dispatch(event):
    pool = os.environ['POOL']
    sweep = event == {'action': 'sweep'}
    test = not sweep and event != {'action': 'status'}
    if test and not eligible(event, int(time.time())):
        return {'state': 'no-eligible-test'}
    # A delayed SDK retry must not create capacity after demand expires.
    ec2 = boto3.client('ec2', config=Config(retries={'total_max_attempts': 1}))
    table = boto3.resource('dynamodb').Table(os.environ['LEASES'])
    key = {'Pool': pool}
    lease = table.get_item(Key=key, ConsistentRead=True).get('Item', {})
    result = dict(pool=pool, config=os.environ['CONFIG'])
    if lease.get('Removing') and not (sweep and lease.get('Token')):
        return dict(result, state='removing')
    if lease.get('Blocked'):
        return dict(result, state='refused', code='BootFailed')
    if not lease and not test:
        return dict(result, state='absent')
    host = owned_host(ec2, pool, lease)
    if not lease:
        if event['dedicatedHost']:
            # An observed host disappeared between status and launch. This
            # request never authorized paying for another one.
            return dict(result, state='retiring')
        return dict(result, **allocate(ec2, table, pool, event))
    if not host:
        # Never expire an ambiguous allocation by time alone. If EC2 later
        # reports it, the sweep will still reconcile and release the host.
        if time.time() - int(lease['Created']) > 300:
            return dict(result, state='unconfirmed')
        return dict(result, state='allocating')
    host_id = host['HostId']
    result['dedicatedHost'] = host_id
    if host['State'] in RELEASED:
        if sweep:
            forget_released(table, lease)
        return dict(result, state='retiring')

    worker = worker_on(ec2, pool, host, lease)
    now = int(time.time())
    age = now - host['AllocationTime'].timestamp()
    if worker and worker['State']['Name'] == 'terminated':
        if not sweep:
            return dict(result, state='retiring')
        lease = dict(lease, Host=host_id, Instance=worker['InstanceId'], Retiring=True)
        table.put_item(Item=lease)
        worker = None
    if sweep and age >= OVERDUE and (worker or host['State'] != 'available' or host['Instances']):
        result['overdue'] = True
    if worker:
        state = worker['State']['Name']
        result['instance'] = worker['InstanceId']
        if state == 'running' and not lease.get('Retiring') and age < DAY:
            ssm = boto3.client('ssm')
            if lease.get('Ready'):
                if not sweep and connected(ssm, worker):
                    return dict(result, state='running', hostKey=lease['Ready'])
                return dict(result, state='running')
            public = ready_key(ssm, pool, worker)
            if public and connected(ssm, worker):
                claim = test and (event['dedicatedHost'], event['instance']) == (host_id, worker['InstanceId'])
                if claim and not eligible(event, int(time.time())):
                    return {'state': 'stale'}
                if claim and 'verifiedKey' not in event and not lease.get('LoginStarted'):
                    # Record intent before SSH so a lost controller or failed
                    # login cannot silently authorize another 24-hour purchase.
                    lease = dict(lease, Booted=True, LoginStarted=True)
                    table.put_item(Item=lease)
                elif sweep and not lease.get('Booted'):
                    table.put_item(Item=dict(lease, Booted=True))
                # Before the first upload, durably pin the verified key. A
                # missing or overwritten SSM parameter must never make the
                # sweeper terminate an admitted (possibly busy) runner.
                if not claim or not lease.get('LoginStarted') or event.get('verifiedKey') != public:
                    return dict(result, state='running', pinRequired=True, probeKey=public,
                                loginStarted=bool(lease.get('LoginStarted')))
                table.put_item(Item=dict(lease, Host=host_id, Instance=worker['InstanceId'], Ready=public))
                return dict(result, state='running', hostKey=public)
            if lease.get('Booted'):
                # One Session Manager outage is not a failed boot. Keep the
                # worker until it reconnects or its admission window closes.
                return dict(result, state='running')
        if (age < DAY and not lease.get('Retiring') and state in ('pending', 'running')
                and now - worker['LaunchTime'].timestamp() < BOOT_LIMIT):
            return dict(result, state=state)
        failed_boot = state in ('running', 'pending') and not lease.get('Ready')
        drained = age >= DAY + DRAIN and state in ('running', 'pending', 'stopping')
        if sweep and (state == 'stopped' or failed_boot or drained):
            # Remember our termination intent before a possibly lost reply.
            # An empty EC2 read alone is not evidence of a failed launch.
            if not lease.get('Retiring'):
                table.put_item(Item=dict(lease, Host=host_id, Instance=worker['InstanceId'], Retiring=True))
            ec2.terminate_instances(InstanceIds=[worker['InstanceId']])
        return dict(result, state='retiring')

    if age >= DAY:
        if sweep and host['State'] == 'available' and not host['Instances']:
            response = ec2.release_hosts(HostIds=[host_id])
            if response['Successful'] == [host_id] and not response.get('Unsuccessful'):
                forget_released(table, lease)
            else:
                raise RuntimeError('Dedicated Host release failed')
        return dict(result, state='retiring')
    if host['State'] != 'available' or host['Instances']:
        return dict(result, state='allocating')
    if DAY - age < BOOT_BUDGET:
        return dict(result, state='retiring')
    before_launch = lease
    if lease.get('Retiring'):
        if lease.get('Retry'):
            return dict(result, state='refused', code='BootAttemptsExhausted')
        # One more boot on this same paid host, only after a known termination,
        # completed scrub, and a fresh job. Never recycle a pinned SSH identity.
        lease = dict(key, Token=lease['Token'], Created=lease['Created'], Host=host_id, Retry=True)
    elif lease.get('Instance'):
        return dict(result, state='allocating')
    if not test or event['dedicatedHost'] != host_id or event['instance']:
        return dict(result, state='allocated', retry=bool(lease.get('Retry')))
    # Only a new admission that observed the scrubbed host can launch
    # with a different client token. Delayed first-boot requests cannot.
    if event.get('retry', False) != bool(lease.get('Retry')):
        return dict(result, state='retiring')
    if not lease.get('Attempted'):
        lease = dict(lease, Host=host_id, Attempted=True)
        table.put_item(Item=lease)
    if not eligible(event, int(time.time())):
        if lease != before_launch:
            table.put_item(Item=before_launch)
        return {'state': 'stale'}
    # The minimum runs from host allocation, not instance launch. Use a
    # deterministic tag so a lost launch response retains the same parameters.
    release_after = str(int(host['AllocationTime'].timestamp()) + DAY)
    tags = [{'Key': 'RunnerPool', 'Value': pool}, {'Key': 'Project', 'Value': 't-runners'}]
    worker_tags = tags + [{'Key': 'RunnerReleaseAfter', 'Value': release_after}]
    try:
        created = ec2.run_instances(MinCount=1, MaxCount=1, ClientToken=worker_token(lease),
                                    TagSpecifications=[{'ResourceType': 'instance', 'Tags': worker_tags},
                                                       {'ResourceType': 'volume', 'Tags': tags}],
                                    Placement={'Tenancy': 'host', 'HostId': host_id, 'Affinity': 'host'},
                                    LaunchTemplate={'LaunchTemplateId': os.environ['TEMPLATE'],
                                                    'Version': os.environ['REVISION']})
    except ClientError as exc:
        code = exc.response['Error']['Code']
        if code in TRANSIENT_LAUNCH:
            # A transient refusal before launch is not a failed boot.
            # Preserve earlier attempts, including ambiguous outcomes.
            if lease != before_launch:
                table.put_item(Item=before_launch)
            return dict(result, state='refused', code=code)
        if code in REFUSALS:
            return dict(result, state='refused', code=code)
        raise
    instance = created['Instances'][0]['InstanceId']
    table.put_item(Item=dict(lease, Host=host_id, Instance=instance))
    return dict(result, state='pending', instance=instance)
