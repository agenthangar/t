"""Regional EC2 runner control plane. Only a prepared job may request a boot."""
import base64
import configparser
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time


ASSETS = Path(__file__).resolve().parents[1] / 'share/runners'
DEVICE = Path.home() / '.aws/t-runners'
SIZES = {'m7i.2xlarge': (8, 32), 'm7i.4xlarge': (16, 64), 'm7i.8xlarge': (32, 128)}
REGION = re.compile(r'(?:af|ap|ca|eu|il|me|mx|sa|us)-[a-z]+-\d')
PROFILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
POOL = re.compile(r't-runners-[0-9a-f]{16}')
KEY = re.compile(r'ssh-ed25519 [A-Za-z0-9+/]{68}')
ACCESS = 't-runners-access'
CAPACITY = 't-runners-capacity'
FUNCTION = 't-runners-dispatch'
AMI_PATH = '/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id'


class Unavailable(ValueError):
    """Surface a bounded error without copying CLI requests or credentials."""


class ProfileError(Unavailable):
    """A bootstrap identity check can be retried before reviewing any changes."""

    def __init__(self, profile, region, detail):
        self.detail = detail
        super().__init__(f'AWS profile {profile} in {region}: {detail}')


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('AWS_', 'COV_CORE_'))}
    return dict(env, AWS_CLI_AUTO_PROMPT='off', AWS_EC2_METADATA_DISABLED='true',
                AWS_MAX_ATTEMPTS='1', AWS_IGNORE_CONFIGURED_ENDPOINT_URLS='true')


def cli(profile, region, *args, timeout=35, missing=None):
    if not PROFILE.fullmatch(profile) or not REGION.fullmatch(region):
        raise ValueError('Choose a named AWS profile and a commercial AWS region.')
    try:
        result = subprocess.run(['aws', '--no-cli-pager', '--profile', profile, '--region', region,
                                 '--output', 'json', *map(str, args)], capture_output=True,
                                stdin=subprocess.DEVNULL, text=True, env=environment(), timeout=timeout)
    except subprocess.TimeoutExpired:
        if args[:2] == ('sts', 'get-caller-identity'):
            raise ProfileError(profile, region, 'Account check timed out. Check your connection.') from None
        raise Unavailable(f'{args[0]} {args[1]} timed out for {profile} in {region}. Verify the outcome before retrying.') from None
    if result.returncode:
        if missing and f'Stack with id {missing} does not exist' in result.stderr:
            return None
        code = re.search(r'An error occurred \(([A-Za-z0-9.]{1,64})\)', result.stderr)
        if args[:2] == ('sts', 'get-caller-identity'):
            error = result.stderr.lower()
            if 'could not connect' in error or 'ssl validation failed' in error:
                detail = 'Cannot reach AWS. Check your connection.'
            elif any(text in error for text in ('sso', 'aws login', 'session has expired', 'token has expired')):
                detail = 'Sign-in expired or unavailable.'
            elif 'unable to locate credentials' in error:
                detail = 'No credentials found for this profile.'
            else:
                detail = 'Account check failed' + (f': {code[1]}' if code else '.')
            raise ProfileError(profile, region, detail)
        detail = code[1] if code else 'check the AWS CLI profile, sign-in and region'
        raise Unavailable(f'{args[0]} {args[1]} failed for {profile} in {region}: {detail}')
    return json.loads(result.stdout) if result.stdout.strip() else {}


def profiles():
    result = subprocess.run(['aws', 'configure', 'list-profiles'], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, check=True, timeout=10, env=environment())
    return [name for name in result.stdout.splitlines() if PROFILE.fullmatch(name)]


def profile_setting(profile, key):
    result = subprocess.run(['aws', 'configure', 'get', key, '--profile', profile],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=10, env=environment())
    return result.stdout.strip() if not result.returncode else ''


def default_region(profile):
    region = profile_setting(profile, 'region')
    return region if REGION.fullmatch(region) else ''


def sign_in_method(profile):
    if profile_setting(profile, 'login_session'):
        return 'console'
    if profile_setting(profile, 'sso_session') or profile_setting(profile, 'sso_start_url'):
        return 'sso'
    return None


def sign_in(profile, method):
    """The user explicitly selected Sign in. AWS owns the foreground terminal."""
    command = {'console': ['aws', 'login'], 'sso': ['aws', 'sso', 'login']}[method]
    result = subprocess.run([*command, '--profile', profile], env=environment(), timeout=600)
    if result.returncode:
        raise Unavailable('AWS sign-in did not complete.')


def stack(profile, region, name):
    value = cli(profile, region, 'cloudformation', 'describe-stacks', '--stack-name', name, missing=name)
    if value is None:
        return None
    item, = value['Stacks']
    if item['StackStatus'] not in ('CREATE_COMPLETE', 'UPDATE_COMPLETE'):
        raise Unavailable(f"{name}: {item['StackStatus']}. Check CloudFormation before retrying.")
    if {'Key': 'Project', 'Value': 't-runners'} not in item.get('Tags', []):
        raise Unavailable(f'{name} belongs to another deployment.')
    return {o['OutputKey']: o['OutputValue'] for o in item.get('Outputs', [])}


def deploy(profile, region, name, template):
    """Create only. Never silently replace a role, network, launch template or disk."""
    with tempfile.TemporaryDirectory(prefix='t-ec2-') as tmp:
        path = Path(tmp) / 'stack.json'
        path.write_text(json.dumps(template, separators=(',', ':')))
        body = ['--template-body', path.as_uri()]
        cli(profile, region, 'cloudformation', 'validate-template', *body)
        cli(profile, region, 'cloudformation', 'create-stack', '--stack-name', name, *body,
            '--capabilities', 'CAPABILITY_NAMED_IAM', '--on-failure', 'DELETE',
            '--tags', 'Key=Project,Value=t-runners')
        try:
            cli(profile, region, 'cloudformation', 'wait', 'stack-create-complete',
                '--stack-name', name, timeout=650)
        except (Unavailable, subprocess.TimeoutExpired):
            # A lost waiter does not imply a failed create. Reconcile exactly
            # once; never issue another mutation on an unconfirmed outcome.
            completed = stack(profile, region, name)
            if completed is None:
                raise
            return completed
    completed = stack(profile, region, name)
    if completed is None:
        raise Unavailable(f'No completed {name} stack. Check CloudFormation events before retrying.')
    return completed


def tool(*args, data=b''):
    result = subprocess.run(list(map(str, args)), input=data, capture_output=True, timeout=40)
    if result.returncode:
        raise Unavailable(f'{Path(args[0]).name} {args[1]} failed. Check device enrollment prerequisites.')
    return result.stdout


def device_name():
    subject = tool('openssl', 'x509', '-in', DEVICE / 'device.pem', '-noout',
                   '-subject', '-nameopt', 'RFC2253').decode().strip()
    matched = re.fullmatch(r'subject=\s*CN=(t-runners-mac-[a-f0-9]{16})', subject)
    if not matched:
        raise Unavailable('Unrecognized device certificate.')
    tool('openssl', 'verify', '-purpose', 'sslclient', '-CAfile', DEVICE / 'anchor.pem', DEVICE / 'device.pem')
    return matched[1]


def enroll(helper):
    """Keep the CA key in memory. Import the device key as non-exportable."""
    if sys.platform != 'darwin':
        raise Unavailable('New device enrollment requires the macOS login Keychain.')
    keychain = tool('security', 'default-keychain', '-d', 'user').decode().strip().strip('"')
    if not keychain.endswith(('/login.keychain-db', '/login.keychain')):
        raise Unavailable('Select the login Keychain for this device.')
    with tempfile.TemporaryDirectory(dir=DEVICE) as tmp:
        ca, cert, csr, ext, key, identity = [Path(tmp) / n for n in ('ca', 'cert', 'csr', 'ext', 'key', 'id')]
        ca_key = tool('openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072')
        tool('openssl', 'req', '-new', '-x509', '-sha256', '-days', '400', '-subj',
             '/CN=t-runners-anchor-' + secrets.token_hex(8), '-key', '/dev/stdin',
             '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
             '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
             '-addext', 'subjectKeyIdentifier=hash', '-out', ca, data=ca_key)
        tool('openssl', 'req', '-new', '-newkey', 'rsa:3072', '-noenc', '-keyout', key,
             '-out', csr, '-sha256', '-subj', '/CN=t-runners-mac-' + secrets.token_hex(8))
        ext.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
                       'extendedKeyUsage=clientAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n')
        tool('openssl', 'x509', '-req', '-in', csr, '-CA', ca, '-CAkey', '/dev/stdin',
             '-set_serial', '0x' + secrets.token_hex(16), '-days', '365', '-sha256',
             '-extfile', ext, '-out', cert, data=ca_key)
        tool('openssl', 'verify', '-purpose', 'sslclient', '-CAfile', ca, cert)
        identity.write_bytes(tool('openssl', 'rsa', '-in', key, '-traditional') + cert.read_bytes())
        tool('security', 'import', identity, '-k', keychain, '-f', 'pemseq', '-x', '-T', helper)
        cert.rename(DEVICE / 'device.pem')
        ca.rename(DEVICE / 'anchor.pem')


def ref(name):
    return {'Ref': name}


def attr(name, key='Arn'):
    return {'Fn::GetAtt': [name, key]}


def sub(text):
    return {'Fn::Sub': text}


def resource(kind, **props):
    return {'Type': 'AWS::' + kind, 'Properties': props}


def allow(actions, resources, **conditions):
    statement = dict(Effect='Allow', Action=actions, Resource=resources)
    if conditions:
        statement['Condition'] = conditions
    return statement


def role(service, statements, **options):
    trust = dict(Effect='Allow', Principal={'Service': service + '.amazonaws.com'}, Action='sts:AssumeRole')
    return resource('IAM::Role', AssumeRolePolicyDocument=dict(Version='2012-10-17', Statement=[trust]),
                    Policies=[dict(PolicyName='SingleRunnerPool',
                                   PolicyDocument=dict(Version='2012-10-17', Statement=statements))], **options)


def template(resources, **outputs):
    return {'AWSTemplateFormatVersion': '2010-09-09', 'Resources': resources,
            'Outputs': {key: {'Value': value} for key, value in outputs.items()}}


def access_template(cn, name):
    pool = cn.replace('mac-', '')
    operator = role('rolesanywhere', [
        allow('lambda:InvokeFunction', sub('arn:aws:lambda:${AWS::Region}:${AWS::AccountId}:function:' + FUNCTION)),
        allow('ssm:StartSession', sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:instance/*'),
              StringEquals={'ssm:resourceTag/RunnerPool': pool},
              BoolIfExists={'ssm:SessionDocumentAccessCheck': 'true'}),
        allow('ssm:StartSession', sub('arn:aws:ssm:${AWS::Region}::document/AWS-StartSSHSession')),
        allow('ssmmessages:OpenDataChannel', sub('arn:aws:ssm:${AWS::Region}:${AWS::AccountId}:session/*'),
              StringEquals={'ssm:resourceTag/aws:ssmmessages:session-id': '${aws:userid}'})
    ], RoleName=name, MaxSessionDuration=3600)
    operator['Properties']['AssumeRolePolicyDocument']['Statement'][0].update(
        Action=['sts:AssumeRole', 'sts:TagSession', 'sts:SetSourceIdentity'],
        Condition={'ArnEquals': {'aws:SourceArn': attr('Anchor', 'TrustAnchorArn')},
                   'StringEquals': {'aws:PrincipalTag/x509Subject/CN': cn}})
    return template({
        'Anchor': resource('RolesAnywhere::TrustAnchor', Name=pool, Enabled=True,
                           Source={'SourceType': 'CERTIFICATE_BUNDLE',
                                   'SourceData': {'X509CertificateData': (DEVICE / 'anchor.pem').read_text()}}),
        'Operator': operator,
        'DeviceProfile': resource('RolesAnywhere::Profile', Name=pool, RoleArns=[attr('Operator')],
                                  DurationSeconds=3600, Enabled=True, AcceptRoleSessionName=False)
    }, Trust=attr('Anchor', 'TrustAnchorArn'), Role=attr('Operator'), Profile=attr('DeviceProfile', 'ProfileArn'))


def access_plan(bootstrap, region):
    account = cli(bootstrap, region, 'sts', 'get-caller-identity')['Account']
    existing = stack(bootstrap, region, ACCESS)
    configured = profiles()
    suffix = '-' + region if 't-runners' in configured and default_region('t-runners') != region else ''
    if existing:
        if existing.get('Role') == f'arn:aws:iam::{account}:role/t-runners-operator-{region}':
            suffix = '-' + region
        elif existing.get('Role') != f'arn:aws:iam::{account}:role/t-runners-operator':
            raise Unavailable('Unexpected runner role in this account.')
        else:
            suffix = ''
    operator = 't-runners' + suffix
    if not existing and operator in configured:
        raise Unavailable('Existing operator profile has no matching access stack. Check the account and region.')
    return dict(bootstrap=bootstrap, region=region, account=account, existing=existing,
                profile=operator, role='t-runners-operator' + suffix)


def verify_operator(spec):
    identity = cli(spec['profile'], spec['region'], 'sts', 'get-caller-identity')
    expected = f"arn:aws:sts::{spec['account']}:assumed-role/{spec['role']}/"
    if identity.get('Account') != spec['account'] or not identity.get('Arn', '').startswith(expected):
        raise Unavailable('The operator profile does not match the reviewed account and role.')


def configure_access(plan):
    bootstrap, region = plan['bootstrap'], plan['region']
    if access_plan(bootstrap, region) != plan:
        raise Unavailable('Account or access stack changed. Review again.')
    DEVICE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if DEVICE.is_symlink() or DEVICE.stat().st_mode & 0o077:
        raise Unavailable('Expected a private ~/.aws/t-runners directory (0700).')
    helper = shutil.which(str(DEVICE / 'aws_signing_helper')) or shutil.which('aws_signing_helper')
    if not helper or not Path(helper).is_absolute() or any(c.isspace() for c in helper):
        raise Unavailable('Install the AWS Roles Anywhere signing helper at a path without spaces.')
    with (DEVICE / 'enroll.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not any((DEVICE / f).exists() for f in ('device.pem', 'anchor.pem')):
            if plan['existing']:
                raise Unavailable('Access belongs to another device. Existing role kept.')
            enroll(helper)
        cn = device_name()
        tool(helper, 'sign-string', '--cert-selector', 'Key=x509Subject,Value=CN=' + cn)
        if not any((DEVICE / f).exists() for f in ('ssh', 'ssh.pub')):
            if stack(bootstrap, region, CAPACITY):
                raise Unavailable('Existing worker SSH identity is missing.')
            tool('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 't-runners', '-f', DEVICE / 'ssh')
        public_key()
        outputs = plan['existing'] or deploy(bootstrap, region, ACCESS, access_template(cn, plan['role']))
        account = plan['account']
        if outputs.get('Role') != f"arn:aws:iam::{account}:role/{plan['role']}":
            raise Unavailable('Unexpected operator role.')
        for key, kind in [('Trust', 'trust-anchor'), ('Profile', 'profile')]:
            if not re.fullmatch(f'arn:aws:rolesanywhere:{region}:{account}:{kind}/[a-f0-9-]+', outputs.get(key, '')):
                raise Unavailable('Unexpected trust anchor or device profile.')
        cmd = [helper, 'credential-process', '--region', region, '--cert-selector', 'Key=x509Subject,Value=CN=' + cn,
               '--trust-anchor-arn', outputs['Trust'], '--profile-arn', outputs['Profile'],
               '--role-arn', outputs['Role'], '--session-duration', '3600']
        cfg = DEVICE.parent / 'config'
        fd = os.open(cfg, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'r+') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            config = configparser.RawConfigParser()
            config.read_file(stream)
            name = 'profile ' + plan['profile']
            if name in config:
                if config[name].get('credential_process') != ' '.join(cmd) or config[name].get('region') != region:
                    raise Unavailable('Operator profile differs. Existing settings kept.')
            else:
                tool(*cmd)  # Confirm issuance before registering the credential process.
                stream.seek(0, os.SEEK_END)
                stream.write(f"\n[{name}]\nregion = {region}\noutput = json\ncredential_process = {' '.join(cmd)}\n")
    verify_operator(plan)
    return {k: plan[k] for k in ('profile', 'region', 'account', 'role')} | {'pool': cn.replace('mac-', '')}


def public_key():
    key = ' '.join((DEVICE / 'ssh.pub').read_text().split()[:2])
    if (not KEY.fullmatch(key) or (DEVICE / 'ssh').is_symlink()
            or tool('ssh-keygen', '-y', '-P', '', '-f', DEVICE / 'ssh').decode().split()[:2] != key.split()):
        raise Unavailable('Expected the matching dedicated runner SSH identity.')
    return key


def price(profile, region, service, unit, usage='', **filters):
    values = cli(profile, 'us-east-1', 'pricing', 'get-products', '--service-code', service, '--filters',
                 *(f'Type=TERM_MATCH,Field={field},Value={value}' for field, value in
                   dict(filters, regionCode=region, locationType='AWS Region').items()))
    rates = set()
    for entry in values['PriceList']:
        item = json.loads(entry)
        if not item['product']['attributes']['usagetype'].endswith(usage):
            continue
        for term in item['terms']['OnDemand'].values():
            for rate in term['priceDimensions'].values():
                if rate['unit'] == unit:
                    rates.add(float(rate['pricePerUnit']['USD']))
    if len(rates) != 1:
        raise Unavailable(f'Check {service} pricing for {region} before creating capacity.')
    return rates.pop()


def capacity_plan(bootstrap, spec, size, idle):
    region = spec['region']
    if size not in SIZES or idle not in (5, 10, 15, 30):
        raise ValueError('Choose a supported instance size and idle interval.')
    if cli(bootstrap, region, 'sts', 'get-caller-identity')['Account'] != spec['account']:
        raise Unavailable('Account changed. Verify access again.')
    if not shutil.which('session-manager-plugin'):
        raise Unavailable('Install the AWS Session Manager plugin for SSH.')
    existing = stack(bootstrap, region, CAPACITY)
    if existing and existing.get('Pool') != spec['pool']:
        raise Unavailable('This region already has a pool for another device.')
    if existing and (existing.get('Size'), existing.get('Idle')) != (size, str(idle)):
        raise Unavailable('Existing pool differs. Reuse its size and timer or remove it before replacing.')
    zones = sorted(v['Location'] for v in cli(bootstrap, region, 'ec2', 'describe-instance-type-offerings',
                   '--location-type', 'availability-zone', '--filters',
                   'Name=instance-type,Values=' + size)['InstanceTypeOfferings'])
    cores, memory = SIZES[size]
    quota = cli(bootstrap, region, 'service-quotas', 'get-service-quota', '--service-code', 'ec2',
                '--quota-code', 'L-1216C47A')['Quota']['Value']
    if not zones or quota < cores:
        raise Unavailable(f'{size} needs a supported zone and at least {cores} Standard On-Demand vCPUs in {region}.')
    ami = (existing['Ami'] if existing else cli(bootstrap, region, 'ssm', 'get-parameter',
                                              '--name', AMI_PATH)['Parameter']['Value'])
    images = cli(bootstrap, region, 'ec2', 'describe-images', '--owners', '099720109477',
                 '--image-ids', ami)['Images']
    if (len(images) != 1 or images[0]['Architecture'] != 'x86_64' or images[0]['State'] != 'available'
            or images[0]['RootDeviceName'] != '/dev/sda1'):
        raise Unavailable('No eligible Canonical Ubuntu x64 image in this region.')
    hourly = price(bootstrap, region, 'AmazonEC2', 'Hrs', instanceType=size, operatingSystem='Linux',
                   tenancy='Shared', preInstalledSw='NA', capacitystatus='Used', operation='RunInstances')
    ip = price(bootstrap, region, 'AmazonVPC', 'Hrs', 'PublicIPv4:InUseAddress', group='VPCPublicIPv4Address')
    disk = price(bootstrap, region, 'AmazonEC2', 'GB-Mo', 'EBS:VolumeUsage.gp3',
                 volumeApiName='gp3', productFamily='Storage')
    return dict(**spec, existing=existing, size=size, idle=idle, ami=ami, zone=existing['Zone'] if existing else zones[0],
                cores=cores, memory=memory, hourly=hourly + ip, disk=64 * disk, quota=quota)


def capacity_template(plan):
    pool, size, ami, zone = (plan[k] for k in ('pool', 'size', 'ami', 'zone'))
    if not POOL.fullmatch(pool) or not REGION.fullmatch(plan['region']) or size not in SIZES:
        raise ValueError('Invalid runner pool, size or region.')
    script = (ASSETS / 'ec2-bootstrap.sh').read_text()
    for name, value in dict(PUBLIC_KEY=public_key(), IDLE=int(plan['idle']) * 60, SLOTS=SIZES[size][0] // 2,
                            REGION=plan['region'], POOL=pool).items():
        script = script.replace('@' + name + '@', str(value))
    code = (ASSETS / 'ec2-dispatch.py').read_text()

    def fingerprint(bootstrap):
        return hashlib.sha256('\n'.join([bootstrap, code, size, ami, zone]).encode()).hexdigest()

    # Existing pools pin the exact user data. Recognize the original package
    # list only if the full template fingerprint (including the key) matches.
    if plan.get('existing'):
        original = script.replace('gcc libc6-dev lsof ', '', 1)
        if fingerprint(original) == plan['existing'].get('Config'):
            script = original
    config = fingerprint(script)
    tags = [dict(Key='RunnerPool', Value=pool), dict(Key='Project', Value='t-runners')]
    vpc = ref('Network')
    param = sub('arn:aws:ssm:${AWS::Region}:${AWS::AccountId}:parameter/' + pool + '/ready')
    instance = sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:instance/*')
    template_arn = sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:launch-template/${Launch}')
    resources = {
        'Network': resource('EC2::VPC', CidrBlock='10.73.0.0/24', EnableDnsSupport=True,
                            EnableDnsHostnames=True, Tags=tags),
        'Internet': resource('EC2::InternetGateway', Tags=tags),
        'Gateway': resource('EC2::VPCGatewayAttachment', VpcId=vpc, InternetGatewayId=ref('Internet')),
        'Subnet': resource('EC2::Subnet', VpcId=vpc, AvailabilityZone=zone, CidrBlock='10.73.0.0/25', Tags=tags),
        'Routes': resource('EC2::RouteTable', VpcId=vpc, Tags=tags),
        'Outbound': dict(resource('EC2::Route', RouteTableId=ref('Routes'), DestinationCidrBlock='0.0.0.0/0',
                                  GatewayId=ref('Internet')), DependsOn='Gateway'),
        'Connection': resource('EC2::SubnetRouteTableAssociation', SubnetId=ref('Subnet'), RouteTableId=ref('Routes')),
        'Group': resource('EC2::SecurityGroup', GroupDescription='Outbound package and SSM access only',
                          VpcId=vpc, Tags=tags, SecurityGroupEgress=[
                              dict(IpProtocol='tcp', FromPort=p, ToPort=p, CidrIp='0.0.0.0/0') for p in (80, 443)]),
        'Worker': role('ec2', [allow('ssm:PutParameter', param),
                               allow(['ssm:UpdateInstanceInformation', 'ssmmessages:CreateControlChannel',
                                      'ssmmessages:OpenControlChannel', 'ssmmessages:CreateDataChannel',
                                      'ssmmessages:OpenDataChannel'], '*')]),
        'Identity': resource('IAM::InstanceProfile', Roles=[ref('Worker')]),
        'Launch': resource('EC2::LaunchTemplate', LaunchTemplateData=dict(
            ImageId=ami, InstanceType=size, IamInstanceProfile={'Arn': attr('Identity')},
            InstanceInitiatedShutdownBehavior='stop',
            MetadataOptions=dict(HttpTokens='required', HttpPutResponseHopLimit=1, HttpProtocolIpv6='disabled'),
            NetworkInterfaces=[dict(DeviceIndex=0, AssociatePublicIpAddress=True, DeleteOnTermination=True,
                                    Groups=[ref('Group')], SubnetId=ref('Subnet'))],
            BlockDeviceMappings=[dict(DeviceName='/dev/sda1', Ebs=dict(Encrypted=True, VolumeType='gp3',
                                                                       VolumeSize=64, DeleteOnTermination=True))],
            TagSpecifications=[dict(ResourceType=kind, Tags=tags) for kind in ('instance', 'volume')],
            UserData=base64.b64encode(script.encode()).decode())),
        'Dispatcher': role('lambda', [
            allow('ec2:DescribeInstances', '*', StringEquals={'aws:RequestedRegion': plan['region']}),
            allow('ssm:GetParameter', param),
            allow('iam:PassRole', attr('Worker'), StringEquals={'iam:PassedToService': 'ec2.amazonaws.com'}),
            allow('ec2:RunInstances', [template_arn, sub('arn:aws:ec2:${AWS::Region}::image/' + ami),
                                       sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:subnet/${Subnet}'),
                                       sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:security-group/${Group}'),
                                       sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:network-interface/*')]),
            allow('ec2:RunInstances', [instance, sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:volume/*')],
                  ArnEquals={'ec2:LaunchTemplate': template_arn}, StringEquals={'aws:RequestTag/RunnerPool': pool}),
            allow('ec2:CreateTags', [instance, sub('arn:aws:ec2:${AWS::Region}:${AWS::AccountId}:volume/*')],
                  StringEquals={'ec2:CreateAction': 'RunInstances', 'aws:RequestTag/RunnerPool': pool}),
            allow('ec2:StartInstances', instance, StringEquals={'ec2:ResourceTag/RunnerPool': pool,
                                                               'ec2:InstanceType': size})]),
        'Dispatch': resource('Lambda::Function', FunctionName=FUNCTION, Code={'ZipFile': code},
                             Role=attr('Dispatcher'), Handler='index.handler', Runtime='python3.13',
                             Timeout=25, ReservedConcurrentExecutions=1,
                             Environment={'Variables': dict(POOL=pool, SIZE=size, SUBNET=ref('Subnet'),
                                                            GROUP=ref('Group'), PROFILE=attr('Identity'), AMI=ami,
                                                            REVISION=attr('Launch', 'LatestVersionNumber'),
                                                            TEMPLATE=ref('Launch'), CONFIG=config)})
    }
    return template(resources, Pool=pool, Size=size, Idle=str(plan['idle']), Zone=zone, Ami=ami, Config=config)


def invoke(spec, request):
    """Synchronous, one attempt. Status is read-only and cannot resurrect a worker."""
    validate(spec)
    if request != {'action': 'status'}:
        if request.get('action') != 'test' or request.get('config') != spec['config']:
            raise Unavailable('Only a prepared test can start this pool.')
    with tempfile.TemporaryDirectory(prefix='t-ec2-') as tmp:
        output = Path(tmp) / 'response.json'
        meta = cli(spec['profile'], spec['region'], 'lambda', 'invoke', '--function-name',
                   f"arn:aws:lambda:{spec['region']}:{spec['account']}:function:{FUNCTION}",
                   '--cli-binary-format', 'raw-in-base64-out', '--payload', json.dumps(request), output)
        if meta.get('FunctionError') or meta.get('StatusCode') != 200:
            raise Unavailable('EC2 dispatcher failed. Inspect the regional pool before retrying.')
        result = json.loads(output.read_bytes())
    if (not isinstance(result, dict) or result.get('pool') != spec['pool']
            or result.get('config') != spec['config']
            or result.get('state') not in ('absent', 'running', 'pending', 'stopped', 'stopping')
            or result['state'] != 'absent' and not re.fullmatch(r'i-[a-f0-9]{17}', str(result.get('instance')))
            or 'hostKey' in result and (result['state'] != 'running' or not KEY.fullmatch(str(result['hostKey'])))):
        raise Unavailable('Pool unavailable or changed. Check access and capacity in t runners setup.')
    return result


def provision(bootstrap, plan):
    region = plan['region']
    verify_operator(plan)
    if cli(bootstrap, region, 'sts', 'get-caller-identity')['Account'] != plan['account']:
        raise Unavailable('Account changed. Review access again.')
    body = capacity_template(plan)
    outputs = stack(bootstrap, region, CAPACITY)
    if outputs != plan['existing']:
        raise Unavailable('Capacity changed. Review again.')
    if not outputs:
        outputs = deploy(bootstrap, region, CAPACITY, body)
    if outputs != {k: v['Value'] for k, v in body['Outputs'].items()}:
        raise Unavailable('Installed capacity differs from this template. Existing resources kept.')
    target = {k: plan[k] for k in ('account', 'profile', 'role', 'pool', 'region', 'size', 'idle')}
    target.update(config=outputs['Config'], provider='ec2', os='linux', arch='x64', capabilities=['tests'])
    invoke(target, {'action': 'status'})
    return target


def removal_plan(bootstrap, target):
    validate(target)
    region = target['region']
    if cli(bootstrap, region, 'sts', 'get-caller-identity')['Account'] != target['account']:
        raise Unavailable('Bootstrap profile is in a different account.')
    outputs = stack(bootstrap, region, CAPACITY)
    if not outputs or outputs.get('Pool') != target['pool'] or outputs.get('Config') != target['config']:
        raise Unavailable('Could not verify the saved capacity stack.')
    state = invoke(target, {'action': 'status'})
    if state['state'] not in ('absent', 'stopped'):
        raise Unavailable('Wait for idle shutdown and finish collecting all results first.')
    return state


def remove_capacity(bootstrap, target, reviewed):
    if removal_plan(bootstrap, target) != reviewed:
        raise Unavailable('Worker changed. Review again.')
    region = target['region']
    # Stop new dispatches before releasing storage. The operator cannot reverse this.
    cli(bootstrap, region, 'lambda', 'put-function-concurrency', '--function-name', FUNCTION,
        '--reserved-concurrent-executions', '0')
    try:
        # The function has a 25s deadline; drain an already accepted invocation.
        time.sleep(26)
        rows = cli(bootstrap, region, 'ec2', 'describe-instances', '--filters',
                   'Name=tag:RunnerPool,Values=' + target['pool'],
                   'Name=instance-state-name,Values=running,pending,stopping,stopped')
        instances = [(i['InstanceId'], i['State']['Name']) for r in rows['Reservations'] for i in r['Instances']]
        expected = [(reviewed['instance'], 'stopped')] if reviewed['state'] == 'stopped' else []
        if instances != expected or rows.get('NextToken'):
            raise Unavailable('Worker changed. Wait for idle shutdown before removal.')
        if instances:
            instance = reviewed['instance']
            cli(bootstrap, region, 'ec2', 'terminate-instances', '--instance-ids', instance)
            cli(bootstrap, region, 'ec2', 'wait', 'instance-terminated', '--instance-ids', instance, timeout=650)
    except BaseException:
        cli(bootstrap, region, 'lambda', 'put-function-concurrency', '--function-name', FUNCTION,
            '--reserved-concurrent-executions', '1')
        raise
    cli(bootstrap, region, 'cloudformation', 'delete-stack', '--stack-name', CAPACITY)
    cli(bootstrap, region, 'cloudformation', 'wait', 'stack-delete-complete', '--stack-name', CAPACITY, timeout=650)
    if instances:
        cli(bootstrap, region, 'ssm', 'delete-parameters', '--names', '/' + target['pool'] + '/ready')
    return True


def validate(spec):
    if (not all(isinstance(spec.get(k), str) and re.fullmatch(pattern, spec[k]) for k, pattern in
                [('profile', PROFILE), ('role', PROFILE), ('account', r'\d{12}'), ('pool', POOL),
                 ('config', r'[a-f0-9]{64}'), ('region', REGION)])
            or (spec['profile'], spec['role']) not in [
                ('t-runners' + suffix, 't-runners-operator' + suffix) for suffix in ('', '-' + spec['region'])]
            or not isinstance(spec.get('size'), str) or spec['size'] not in SIZES
            or type(spec.get('idle')) is not int or spec['idle'] not in (5, 10, 15, 30)
            or (spec.get('os'), spec.get('arch')) != ('linux', 'x64')):
        raise ValueError('Invalid managed EC2 runner. Use t runners setup to verify its settings.')


@contextmanager
def transport(target):
    """Pin the host key published by the worker via SSM. Never use user SSH aliases."""
    validate(target)
    instance = target.get('instance', '')
    if (not re.fullmatch(r'i-[a-f0-9]{17}', instance) or target.get('host') != 'tjob@' + instance
            or not KEY.fullmatch(target.get('host_key', ''))):
        raise Unavailable('Missing or invalid EC2 host identity.')
    with tempfile.TemporaryDirectory(prefix='t-runner-ssh-', dir='/tmp') as tmp:
        hosts = Path(tmp) / 'known_hosts'
        hosts.write_text(instance + ' ' + target['host_key'] + '\n')
        # ProxyCommand runs under the login shell. Only validated tokens are interpolated.
        proxy = shlex.join(['aws', '--profile', target['profile'], '--region', target['region'],
                            'ssm', 'start-session', '--target', instance,
                            '--document-name', 'AWS-StartSSHSession', '--parameters', 'portNumber=22'])
        yield ['-F', '/dev/null', '-o', 'IdentitiesOnly=yes', '-o', 'IdentityAgent=none',
               '-i', str(DEVICE / 'ssh'), '-o', 'GlobalKnownHostsFile=/dev/null',
               '-o', 'UserKnownHostsFile=' + str(hosts), '-o', 'StrictHostKeyChecking=yes',
               '-o', 'ConnectTimeout=18', '-o', 'ProxyCommand=' + proxy]
